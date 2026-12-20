"""
Overlay click-through de arraste com física real ("Órbita em Arco" + "Levantar & Mergulhar").

- Motor de física puro (`DragPhysicsEngine`): testável sem janela na tela.
  - Arrastar para a esquerda inclina os cards para a direita (`tilt` proporcional à aceleração + velocidade).
  - Frenagem com mola superamortecida (`ζ = 1.08`, Euler semi-implícito 4 subpassos): 0% de overshoot.
  - Pick-up (`280 ms`): sobe 18 px abrindo em leque na órbita.
  - Drop (`280 ms`): converge e mergulha no ponto de soltura com anel sutil de confirmação.
  - Cancelar (`240 ms`): recolhe suave em direção ao widget.
- Janela flutuante (`DragPhysicsOverlay`): compacta (`360 x 220`), `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`,
  tocada pelo `FrameTimer` sincronizado no vblank durante o `QDrag.exec()` nativo do Windows.
"""

from __future__ import annotations

import math
import sys
import time
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QCursor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import refresh_interval_ms
from app.core.widget_animator import animations_enabled
from app.hub.theme import HubTheme
from app.widgets.file_tray.card_painter import (
    DOC_ASPECT,
    paint_doc_card,
    palette_for,
    resolve_tray_theme,
)
from app.widgets.file_tray.tray_state import DampedSpring, ExtGroup

CARD_W = 58.0
CARD_H = round(CARD_W * DOC_ASPECT)   # 76.0
OVERLAY_W = 540
OVERLAY_H = 240
CURSOR_ANCHOR_X = 200.0
CURSOR_ANCHOR_Y = OVERLAY_H - 52.0    # espaço generoso acima e à direita do ponteiro para órbita, tilt e desvio

PICKUP_DUR_S = 0.28
DROP_DUR_S = 0.28
CANCEL_DUR_S = 0.24
BRAKE_TAU_S = 0.28
BRAKE_ZETA = 1.08
NATIVE_DRAG_POLL_S = 0.08             # checagem leve (~12 Hz) de SysDragImage, custo zero no DWM


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _ease_out_quart(u: float) -> float:
    c = _clamp(u, 0.0, 1.0)
    return 1.0 - (1.0 - c) ** 4


def _ease_in_cubic(u: float) -> float:
    c = _clamp(u, 0.0, 1.0)
    return c * c * c


def _ease_out_cubic(u: float) -> float:
    c = _clamp(u, 0.0, 1.0)
    return 1.0 - (1.0 - c) ** 3


@dataclass
class CardPose:
    group: ExtGroup
    x: float
    y: float
    angle_deg: float
    scale: float
    opacity: float


class DragPhysicsEngine:
    """Física pura da Órbita em Arco + Pick-up/Drop ("Levantar & Mergulhar"), sem overshoot."""

    def __init__(
        self,
        groups: list[ExtGroup],
        cursor_x: float = 0.0,
        cursor_y: float = 0.0,
        origin_x: float = 0.0,
        origin_y: float = 0.0,
        animated: bool = True,
    ):
        self.groups = list(groups)
        self.animated = bool(animated)
        self.phase: str = "pickup" if self.animated else "drag"   # pickup | drag | drop | cancel | done
        self.phase_t: float = 0.0
        self.phase_dur: float = PICKUP_DUR_S

        self.cursor_x = float(cursor_x)
        self.cursor_y = float(cursor_y)
        self._prev_x = self.cursor_x
        self._prev_y = self.cursor_y
        self.origin_x = float(origin_x)
        self.origin_y = float(origin_y)
        self.drop_x = self.cursor_x
        self.drop_y = self.cursor_y

        self.vx = 0.0
        self._prev_vx = 0.0
        self.smooth_ax = 0.0
        self.orbit_angle = 0.0

        # Molas superamortecidas (ζ = 1.08 => 0% de overshoot na frenagem!)
        self.tilt = DampedSpring(0.0, tau=BRAKE_TAU_S, zeta=BRAKE_ZETA, eps=0.02)
        self.lag_x = DampedSpring(0.0, tau=BRAKE_TAU_S * 0.9, zeta=BRAKE_ZETA, eps=0.05)

        # Desvio lateral suave quando o Windows/WhatsApp exibe o balão nativo (`SysDragImage`)
        self.native_drag_visible: bool = False
        self.dodge_x = DampedSpring(0.0, tau=0.22, zeta=BRAKE_ZETA, eps=0.05)
        self.dodge_y = DampedSpring(0.0, tau=0.22, zeta=BRAKE_ZETA, eps=0.05)

    def set_cursor(self, x: float, y: float):
        self.cursor_x = float(x)
        self.cursor_y = float(y)

    def set_native_drag_visible(self, visible: bool):
        visible = bool(visible)
        if visible == self.native_drag_visible:
            return
        self.native_drag_visible = visible
        if visible and self.groups:
            n = len(self.groups)
            cluster_half_w = (n - 1) * 21.0 + CARD_W * 0.5
            self.dodge_x.set(cluster_half_w + 58.0, animate=self.animated)
            self.dodge_y.set(16.0, animate=self.animated)
        else:
            self.dodge_x.set(0.0, animate=self.animated)
            self.dodge_y.set(0.0, animate=self.animated)

    def finish(self, dropped: bool):
        if self.phase in ("drop", "cancel", "done"):
            return
        self.drop_x = self.cursor_x
        self.drop_y = self.cursor_y
        if not self.animated:
            self.phase = "done"
            return
        self.phase = "drop" if dropped else "cancel"
        self.phase_t = 0.0
        self.phase_dur = DROP_DUR_S if dropped else CANCEL_DUR_S

    def done(self) -> bool:
        return self.phase == "done"

    def ripple_progress(self) -> Optional[float]:
        if self.phase != "drop":
            return None
        return _clamp(self.phase_t / max(0.05, self.phase_dur), 0.0, 1.0)

    def step(self, dt: float):
        dt = max(0.001, min(0.05, float(dt)))
        if self.phase == "done":
            return

        if self.phase in ("pickup", "drag"):
            inst_vx = (self.cursor_x - self._prev_x) / dt
            self._prev_x = self.cursor_x
            self._prev_y = self.cursor_y

            vel_alpha = 1.0 - math.exp(-26.0 * dt)
            self.vx += (inst_vx - self.vx) * vel_alpha

            inst_ax = (self.vx - self._prev_vx) / dt
            self._prev_vx = self.vx
            acc_alpha = 1.0 - math.exp(-16.0 * dt)
            self.smooth_ax += (inst_ax - self.smooth_ax) * acc_alpha

            # Arrastar para a esquerda (vx < 0) inclina para a direita (+tilt).
            # A aceleração reforça o tilt apenas ao ACELERAR na direção do movimento; na frenagem
            # (desaceleração para parar), nunca inverte o sinal — garantindo 0% de overshoot!
            accel_boost = self.smooth_ax if (inst_vx * self.smooth_ax > 0.0) else 0.0
            raw_tilt = _clamp(-(self.vx * 0.017) - (accel_boost * 0.0026), -26.0, 26.0)
            raw_lag = _clamp(-(self.vx * 0.026) - (accel_boost * 0.0016), -44.0, 44.0)
            self.tilt.set(raw_tilt, animate=self.animated)
            self.lag_x.set(raw_lag, animate=self.animated)
            self.tilt.step(dt)
            self.lag_x.step(dt)
            self.dodge_x.step(dt)
            self.dodge_y.step(dt)
            self.orbit_angle += dt * 1.15
        else:
            # Em drop/cancel o tilt continua assentando sem overshoot
            self.tilt.set(0.0, animate=True)
            self.lag_x.set(0.0, animate=True)
            self.tilt.step(dt)
            self.lag_x.step(dt)
            self.dodge_x.step(dt)
            self.dodge_y.step(dt)

        if self.phase in ("pickup", "drop", "cancel"):
            self.phase_t += dt
            if self.phase_t >= self.phase_dur:
                if self.phase == "pickup":
                    self.phase = "drag"
                    self.phase_t = 0.0
                else:
                    self.phase = "done"

    def poses(self, anchor_x: float = CURSOR_ANCHOR_X, anchor_y: float = CURSOR_ANCHOR_Y) -> list[CardPose]:
        """Calcula a pose de cada mini-card relativa a `(anchor_x, anchor_y)`."""
        n = len(self.groups)
        if n == 0 or self.phase == "done":
            return []

        mid = (n - 1) * 0.5
        speed = abs(self.vx)
        base_x = anchor_x + self.dodge_x.x
        base_y = anchor_y - 64.0 + self.dodge_y.x
        arc_spread = 42.0 + min(10.0, speed * 0.01)

        out: list[CardPose] = []
        for i, grp in enumerate(self.groups):
            off = i - mid
            sway = math.sin(self.orbit_angle * 1.4 + i * 0.9) * 3.2
            x = base_x + off * arc_spread + self.lag_x.x * (1.0 + abs(off) * 0.14)
            y = base_y + abs(off) * 7.0 + sway
            rot = off * 7.5 + self.tilt.x * (1.0 + off * 0.08)
            scale = 1.0
            opacity = 1.0

            if self.phase == "pickup":
                raw_u = self.phase_t / max(0.05, self.phase_dur)
                u = _ease_out_quart(raw_u)
                y += (1.0 - u) * 18.0
                x = anchor_x + (x - anchor_x) * (0.45 + 0.55 * u)
                scale = 0.78 + 0.22 * u
                opacity = min(1.0, raw_u * 1.8)
            elif self.phase == "drop":
                raw_u = self.phase_t / max(0.05, self.phase_dur)
                u = _ease_in_cubic(raw_u)
                x = x + (anchor_x - x) * u
                y = y + (anchor_y - y) * u
                scale = 1.0 - 0.42 * u
                opacity = max(0.0, 1.0 - raw_u * 1.15)
            elif self.phase == "cancel":
                raw_u = self.phase_t / max(0.05, self.phase_dur)
                u = _ease_out_cubic(raw_u)
                dx = _clamp(self.origin_x - self.drop_x, -90.0, 90.0)
                dy = _clamp(self.origin_y - self.drop_y, -70.0, 70.0)
                x += dx * u * 0.65
                y += dy * u * 0.65
                scale = 1.0 - 0.18 * u
                opacity = max(0.0, 1.0 - raw_u * 1.25)

            out.append(CardPose(group=grp, x=x, y=y, angle_deg=rot, scale=scale, opacity=opacity))
        return out


def _apply_win32_click_through(hwnd: int):
    """Garante que o overlay jamais intercepte hit-test do Windows durante o OLE Drag & Drop."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        import ctypes

        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_TOPMOST = 0x00000008
        WS_EX_LAYERED = 0x00080000
        WS_EX_NOACTIVATE = 0x08000000
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        SWP_FRAMECHANGED = 0x0020
        HWND_TOPMOST = -1

        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        wanted = style | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_NOACTIVATE
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, wanted)
        user32.SetWindowPos(
            hwnd, HWND_TOPMOST, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception:
        pass


def _detect_native_drag_image() -> bool:
    """
    Detecta de forma somente-leitura (~2 µs, zero SetWindowPos) se o Windows Shell / Chrome / WhatsApp
    está exibindo o balão nativo `SysDragImage` para cedermos espaço suavemente ao lado dele.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW("SysDragImage", None)
        return bool(hwnd and user32.IsWindowVisible(hwnd))
    except Exception:
        return False


class DragPhysicsOverlay(QWidget):
    """Janela transparente click-through que acompanha o cursor enquanto o `QDrag` está ativo."""

    def __init__(
        self,
        groups: list[ExtGroup],
        origin_global: QPointF,
        theme: Optional[HubTheme | str] = None,
    ):
        super().__init__(None)
        self._theme = resolve_tray_theme(theme)
        self._pal = palette_for(self._theme)

        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(OVERLAY_W, OVERLAY_H)

        cur = QCursor.pos()
        self.engine = DragPhysicsEngine(
            groups=groups,
            cursor_x=float(cur.x()),
            cursor_y=float(cur.y()),
            origin_x=float(origin_global.x()),
            origin_y=float(origin_global.y()),
            animated=animations_enabled(),
        )
        self._last_ts = time.perf_counter()
        self._last_native_poll = 0.0
        self._finished = False

        self._clock = FrameTimer(self)
        self._clock.setTimerType(Qt.TimerType.PreciseTimer)
        self._clock.timeout.connect(self._on_tick)

        self._move_to_cursor(cur.x(), cur.y())

    def start(self):
        self.show()
        self._last_ts = time.perf_counter()
        self._clock.start(refresh_interval_ms(self))

    def finish(self, dropped: bool):
        if self._finished:
            return
        self._finished = True
        cur = QCursor.pos()
        self.engine.set_cursor(float(cur.x()), float(cur.y()))
        self.engine.finish(dropped=dropped)
        if self.engine.done():
            self._teardown()
            return
        if not self._clock.isActive():
            self._last_ts = time.perf_counter()
            self._clock.start(refresh_interval_ms(self))

    def showEvent(self, event):
        super().showEvent(event)
        _apply_win32_click_through(int(self.winId()))

    def _move_to_cursor(self, gx: float, gy: float):
        x = int(round(gx - CURSOR_ANCHOR_X))
        y = int(round(gy - CURSOR_ANCHOR_Y))
        if self.x() != x or self.y() != y:
            self.move(x, y)

    def _on_tick(self):
        now = time.perf_counter()
        dt = max(0.001, min(0.05, now - self._last_ts))
        self._last_ts = now

        if not self._finished:
            cur = QCursor.pos()
            self.engine.set_cursor(float(cur.x()), float(cur.y()))
            self._move_to_cursor(cur.x(), cur.y())
            if now - self._last_native_poll >= NATIVE_DRAG_POLL_S:
                self._last_native_poll = now
                self.engine.set_native_drag_visible(_detect_native_drag_image())

        self.engine.step(dt)
        if self.engine.done():
            self._teardown()
            return
        self.update()

    def _teardown(self):
        self._clock.stop()
        self.hide()
        self.deleteLater()

    def paintEvent(self, event):
        poses = self.engine.poses()
        ripple = self.engine.ripple_progress()
        if not poses and ripple is None:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        # Anel de confirmação ao soltar ("Mergulhar")
        if ripple is not None and 0.0 < ripple < 1.0:
            e = _ease_out_cubic(ripple)
            r = 8.0 + e * 30.0
            col = QColor(self._pal.accent)
            col.setAlpha(int(round((1.0 - e) * 210)))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, 2.0))
            p.drawEllipse(QPointF(CURSOR_ANCHOR_X, CURSOR_ANCHOR_Y), r, r)

        for pose in poses:
            paint_doc_card(
                p,
                pose.x,
                pose.y,
                CARD_W,
                CARD_H,
                pose.group,
                self._pal,
                angle_deg=pose.angle_deg,
                scale=pose.scale,
                opacity=pose.opacity,
                show_lines=True,
                show_size=True,
                paint_badge=True,
            )

        p.end()
