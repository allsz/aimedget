"""
Camada de efeitos vetoriais/pixmap para as linhas de celular do Hub:
- Double Trapdoor Hinge ao desparear (`play_trapdoor_hinge`): divide o botão em 2 metades articuladas
  pelas bordas externas (±44°), depois solta com gravidade e fade.
- Orb Morph & Drop ao remover (`play_orb_morph_and_drop`): nome/subtítulo condensam em um ponto branco
  → voam para o badge de bateria+celular com pulso de fusão → compactam em um orbe luminoso que desliza
  até acima da lixeira aberta e cai lá dentro → tampa fecha com bounce elástico.
"""

from __future__ import annotations

import math
import time
from typing import Callable, Optional

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QRegion
from PySide6.QtWidgets import QWidget

from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.hub.theme import HubTheme


def grab_transparent(widget: QWidget, rect: Optional[QRect] = None) -> QPixmap:
    """Captura `widget` (ou `rect` dentro dele) em um QPixmap com fundo realmente transparente.

    `QWidget.grab()` passa `DrawWindowBackground`, que em temas com cartão transparente (como o Outono, cujo
    fundo é pintado pelo `DotField`) cai no `QPalette.Window` padrão do Windows (cinza escuro `#1E1E1E`) e gera
    um quadrado preto atrás de badges arredondados e pílulas. Sem `DrawWindowBackground`, o fundo fica limpo."""
    src = widget.rect() if rect is None else rect
    dpr = float(widget.devicePixelRatioF() or 1.0)
    pm = QPixmap(max(1, round(src.width() * dpr)), max(1, round(src.height() * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    widget.render(pm, QPoint(0, 0), QRegion(src), QWidget.RenderFlag.DrawChildren)
    return pm


def ease_out_cubic(t: float) -> float:
    return 1.0 - (1.0 - t) ** 3


def ease_in_cubic(t: float) -> float:
    return t * t * t


def ease_in_out_cubic(t: float) -> float:
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def ease_out_back(t: float) -> float:
    c1 = 1.70158
    c3 = c1 + 1.0
    return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


class _TrapdoorJob:
    def __init__(self, pixmap: QPixmap, origin: QPointF, duration_s: float, on_done: Optional[Callable[[], None]]):
        self.pixmap = pixmap
        self.origin = origin
        self.duration_s = max(0.05, duration_s)
        self.on_done = on_done
        self.t0 = time.perf_counter()
        self.progress = 0.0

    def step(self, now: float) -> bool:
        self.progress = min(1.0, (now - self.t0) / self.duration_s)
        return self.progress < 1.0

    def paint(self, p: QPainter):
        dpr = self.pixmap.devicePixelRatio() or 1.0
        w = self.pixmap.width() / dpr
        h = self.pixmap.height() / dpr
        if w <= 1.0 or h <= 1.0:
            return
        t = self.progress
        if t < 0.48:
            k = ease_out_cubic(t / 0.48)
            ang = 44.0 * k
            dy = 0.0
            op = 1.0
        else:
            k = (t - 0.48) / 0.52
            ang = lerp(44.0, 62.0, k)
            dy = 48.0 * (k * k)
            op = max(0.0, 1.0 - (k ** 1.25))

        half_w = w / 2.0
        src_half_w = self.pixmap.width() / 2.0
        src_h = float(self.pixmap.height())

        # Metade esquerda (pivô na borda esquerda: (origin.x, origin.y + h/2))
        p.save()
        p.setOpacity(op)
        p.translate(self.origin.x(), self.origin.y() + h / 2.0 + dy)
        p.rotate(ang)
        p.drawPixmap(
            QRectF(0.0, -h / 2.0, half_w, h),
            self.pixmap,
            QRectF(0.0, 0.0, src_half_w, src_h),
        )
        p.restore()

        # Metade direita (pivô na borda direita: (origin.x + w, origin.y + h/2))
        p.save()
        p.setOpacity(op)
        p.translate(self.origin.x() + w, self.origin.y() + h / 2.0 + dy)
        p.rotate(-ang)
        p.drawPixmap(
            QRectF(-half_w, -h / 2.0, half_w, h),
            self.pixmap,
            QRectF(src_half_w, 0.0, src_half_w, src_h),
        )
        p.restore()


class _OrbDropJob:
    def __init__(
        self,
        badge_pix: QPixmap,
        text_pix: QPixmap,
        text_rect: QRectF,
        badge_rect: QRectF,
        bin_center: QPointF,
        theme: HubTheme,
        duration_s: float,
        on_lid_angle: Callable[[float], None],
        on_chomp: Callable[[float, float], None],
        on_done: Callable[[], None],
    ):
        self.badge_pix = badge_pix
        self.text_pix = text_pix
        self.text_rect = text_rect
        self.badge_rect = badge_rect
        self.bin_center = bin_center
        self.theme = theme
        self.duration_s = max(0.1, duration_s)
        self.on_lid_angle = on_lid_angle
        self.on_chomp = on_chomp
        self.on_done = on_done
        self.t0 = time.perf_counter()
        self.progress = 0.0

    def step(self, now: float) -> bool:
        self.progress = min(1.0, (now - self.t0) / self.duration_s)
        t = self.progress

        # Atualiza ângulo da tampa e chomp da lixeira em tempo real
        # Fases: 0..0.22 texto->ponto | 0.22..0.38 ponto->badge | 0.38..0.50 absorção |
        #        0.50..0.86 orbe desliza e cai | 0.86..1.00 tampa fecha + chomp
        if t < 0.48:
            self.on_lid_angle(0.0)
            self.on_chomp(1.0, 1.0)
        elif t < 0.86:
            open_k = ease_out_back(min(1.0, (t - 0.48) / 0.10))
            self.on_lid_angle(38.0 * max(0.0, min(1.15, open_k)))
            self.on_chomp(1.0, 1.0)
        else:
            u = (t - 0.86) / 0.14
            close_k = max(0.0, 1.0 - ease_out_cubic(min(1.0, u / 0.35)))
            self.on_lid_angle(38.0 * close_k)
            if u < 0.4:
                c = ease_out_cubic(u / 0.4)
                self.on_chomp(lerp(1.0, 1.22, c), lerp(1.0, 0.82, c))
            else:
                c = ease_in_out_cubic((u - 0.4) / 0.6)
                self.on_chomp(lerp(1.22, 1.0, c), lerp(0.82, 1.0, c))

        return self.progress < 1.0

    def paint(self, p: QPainter):
        t = self.progress
        dot_color = QColor("#FFFFFF" if self.theme.is_dark else "#1F1E1D")
        accent = QColor(self.theme.accent)

        badge_cx = self.badge_rect.center().x()
        badge_cy = self.badge_rect.center().y()
        dot_x0 = self.text_rect.left() + min(44.0, self.text_rect.width() * 0.35)
        dot_y0 = self.text_rect.center().y()

        # 1) 0.00 -> 0.22: Nome + subtítulo condensam em um ponto branco
        if t < 0.22:
            u = t / 0.22
            k = ease_in_out_cubic(u)
            # Badge permanece firme no lugar
            p.drawPixmap(self.badge_rect, self.badge_pix, QRectF(self.badge_pix.rect()))

            # Texto encolhe e some
            p.save()
            p.setOpacity(max(0.0, 1.0 - u * 1.35))
            p.translate(self.text_rect.left() - 10.0 * k, self.text_rect.center().y())
            p.scale(lerp(1.0, 0.18, k), lerp(1.0, 0.12, k))
            p.drawPixmap(
                QRectF(0.0, -self.text_rect.height() / 2.0, self.text_rect.width(), self.text_rect.height()),
                self.text_pix,
                QRectF(self.text_pix.rect()),
            )
            p.restore()

            # Ponto branco surge
            if u > 0.35:
                dt = (u - 0.35) / 0.65
                s = lerp(0.0, 1.25, ease_out_cubic(dt / 0.7)) if dt < 0.7 else lerp(1.25, 1.0, (dt - 0.7) / 0.3)
                p.save()
                p.setOpacity(min(1.0, dt * 1.8))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(dot_color)
                p.drawEllipse(QPointF(dot_x0, dot_y0), 5.0 * s, 5.0 * s)
                p.restore()
            return

        # 2) 0.22 -> 0.38: Ponto branco voa para o badge de bateria+celular
        if t < 0.38:
            u = (t - 0.22) / 0.16
            k = ease_in_cubic(u)
            p.drawPixmap(self.badge_rect, self.badge_pix, QRectF(self.badge_pix.rect()))

            cx = lerp(dot_x0, badge_cx, k)
            cy = lerp(dot_y0, badge_cy, k) - math.sin(u * math.pi) * 10.0
            sx = 1.0 + math.sin(u * math.pi) * 0.75
            sy = 1.0 - math.sin(u * math.pi) * 0.28
            op = 1.0 if u <= 0.85 else max(0.0, 1.0 - (u - 0.85) / 0.15)
            p.save()
            p.setOpacity(op)
            p.translate(cx, cy)
            p.scale(sx, sy)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(dot_color)
            p.drawEllipse(QPointF(0.0, 0.0), 5.0, 5.0)
            p.restore()
            return

        # 3) 0.38 -> 0.50: Pulso de absorção + anel de fusão no badge
        if t < 0.50:
            u = (t - 0.38) / 0.12
            pop = lerp(1.0, 1.18, ease_out_cubic(u / 0.45)) if u < 0.45 else lerp(1.18, 1.0, ease_in_out_cubic((u - 0.45) / 0.55))
            p.save()
            p.translate(badge_cx, badge_cy)
            p.scale(pop, pop)
            p.drawPixmap(
                QRectF(-self.badge_rect.width() / 2.0, -self.badge_rect.height() / 2.0,
                       self.badge_rect.width(), self.badge_rect.height()),
                self.badge_pix,
                QRectF(self.badge_pix.rect()),
            )
            p.restore()

            ring_r = 24.0 * lerp(0.65, 1.38, ease_out_cubic(u))
            ring_col = QColor(dot_color)
            ring_col.setAlphaF(max(0.0, 0.9 * (1.0 - u)))
            p.save()
            p.setPen(QPen(ring_col, 2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(badge_cx, badge_cy), ring_r, ring_r)
            p.restore()
            return

        # 4) 0.50 -> 0.86: Compacta em orbe luminoso, desliza acima da lixeira e cai dentro
        if t < 0.86:
            u = (t - 0.50) / 0.36
            dx_total = self.bin_center.x() - badge_cx
            dy_total = self.bin_center.y() - badge_cy
            if u < 0.68:
                g = ease_in_out_cubic(u / 0.68)
                x = badge_cx + dx_total * g
                y = badge_cy - 34.0 * math.sin(g * math.pi * 0.5)
                sc = lerp(1.0, 0.42, min(1.0, u / 0.35))
                badge_op = max(0.0, 1.0 - u * 3.2)
                orb_op = min(1.0, u * 3.0)
                total_op = 1.0
            else:
                d = ease_in_cubic((u - 0.68) / 0.32)
                x = badge_cx + dx_total
                y = lerp(badge_cy - 34.0, badge_cy + dy_total, d)
                sc = lerp(0.42, 0.18, d)
                badge_op = 0.0
                orb_op = 1.0
                total_op = 1.0 if d <= 0.72 else max(0.0, 1.0 - (d - 0.72) / 0.28)

            if badge_op > 0.01:
                p.save()
                p.setOpacity(badge_op * total_op)
                p.translate(x, y)
                p.scale(sc, sc)
                p.drawPixmap(
                    QRectF(-self.badge_rect.width() / 2.0, -self.badge_rect.height() / 2.0,
                           self.badge_rect.width(), self.badge_rect.height()),
                    self.badge_pix,
                    QRectF(self.badge_pix.rect()),
                )
                p.restore()

            if orb_op > 0.01:
                orb_r = 12.0 * sc
                glow = QColor(accent)
                glow.setAlphaF(0.32 * orb_op * total_op)
                p.save()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(glow)
                p.drawEllipse(QPointF(x, y), orb_r * 1.6, orb_r * 1.6)
                core = QColor(accent)
                core.setAlphaF(orb_op * total_op)
                p.setBrush(core)
                p.drawEllipse(QPointF(x, y), orb_r, orb_r)
                p.restore()


class PhoneRowFxOverlay(QWidget):
    """Camada transparente sobre o PhoneBatteryCard para animações que ultrapassam a altura da linha."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent;")
        self._jobs: list = []
        self._timer = FrameTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def is_running(self) -> bool:
        return bool(self._jobs)

    def sync_geometry(self):
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())

    def _start_job(self, job):
        self.sync_geometry()
        self._jobs.append(job)
        self.show()
        self.raise_()
        if not self._timer.isActive():
            self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._timer.start()
        self.update()

    def play_trapdoor_hinge(
        self,
        pixmap: QPixmap,
        origin: QPointF,
        on_done: Optional[Callable[[], None]] = None,
        duration_ms: int = 560,
    ):
        self._start_job(_TrapdoorJob(pixmap, origin, duration_ms / 1000.0, on_done))

    def play_orb_morph_and_drop(
        self,
        badge_pix: QPixmap,
        text_pix: QPixmap,
        text_rect: QRectF,
        badge_rect: QRectF,
        bin_center: QPointF,
        theme: HubTheme,
        on_lid_angle: Callable[[float], None],
        on_chomp: Callable[[float, float], None],
        on_done: Callable[[], None],
        duration_ms: int = 1280,
    ):
        self._start_job(_OrbDropJob(
            badge_pix, text_pix, text_rect, badge_rect, bin_center, theme,
            duration_ms / 1000.0, on_lid_angle, on_chomp, on_done,
        ))

    def _tick(self):
        now = time.perf_counter()
        finished = []
        alive = []
        for job in self._jobs:
            if job.step(now):
                alive.append(job)
            else:
                finished.append(job)
        self._jobs = alive
        self.update()
        if not self._jobs:
            self._timer.stop()
            self.hide()
        for job in finished:
            if isinstance(job, _OrbDropJob):
                job.on_lid_angle(0.0)
                job.on_chomp(1.0, 1.0)
            if job.on_done is not None:
                job.on_done()

    def paintEvent(self, _event):
        if not self._jobs:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for job in self._jobs:
            job.paint(p)
        p.end()
