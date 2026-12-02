"""
Alça de redimensionamento (3 pontos diagonais no canto inferior direito), a mesma em todos os widgets.

A COR da alça não vem do tema do app nem de uma regra por skin: vem do que está pintado embaixo dela. `GripInk`
tira uma amostra pequena do próprio widget em volta da alça (sem a alça), mede a luminância (app/core/contrast.py)
e escolhe a tinta com mais contraste: grafite sobre fundo claro, branco sobre fundo escuro. Assim funciona igual para
cartões lisos, gradientes, capas de álbum, céus animados e skins de arte importadas, sem código por widget.

Uso em qualquer widget:

    self._grip_ink = GripInk(self)                       # no __init__
    paint_resize_grip(p, self._grip_ink, x, y, alpha=…)  # no paintEvent, no lugar dos pontos

A primeira amostra é tomada logo depois do primeiro quadro em que a alça aparece (até lá ela não é pintada: um
quadro de diferença, imperceptível). Depois disso, a amostra é refeita de tempos em tempos enquanto a alça está à
vista; se a tinta mudar de lado, a troca é uma dissolvência de DURATION_MS (a mesma das trocas de tema), nunca um corte.
"""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QBrush, QColor, QPainter
from PySide6.QtWidgets import QWidget

from app.core.contrast import image_luminance, luminance_of, pick_ink
from app.core.theme_crossfade import DURATION_MS
from app.core.widget_animator import animations_enabled

LIGHT_INK = QColor(255, 255, 255)
DARK_INK = QColor(36, 36, 40)   # grafite: mais macio que o preto, a mesma tinta escura que a alça já usava
_INKS = {"light": LIGHT_INK, "dark": DARK_INK}
_LUM = {"light": luminance_of(LIGHT_INK), "dark": luminance_of(DARK_INK)}

REFRESH_S = 0.75     # de quanto em quanto tempo a amostra é refeita enquanto a alça está à vista
HYSTERESIS = 1.12    # a outra tinta só vence com 12% a mais de contraste (fundo perto do empate não pisca)
SAMPLE_PAD = 4.0     # px além dos pontos, de cada lado, que entram na amostra


def paint_resize_dots(
    painter: QPainter,
    grip_x: float,
    grip_y: float,
    color: QColor,
    alpha: int = 145,
    scale: float = 1.0,
    radius: float = 1.4,
    spacing: float = 4.2,
) -> None:
    """
    Desenha os 3 pontos diagonais no canto inferior direito ancorados em (grip_x, grip_y):
    um ponto no vértice (grip_x, grip_y), um à esquerda e um acima.
    """
    col = QColor(color)
    col.setAlpha(max(0, min(255, int(round(col.alphaF() * alpha)))))

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(col))

    r = radius * scale
    step = spacing * scale
    painter.drawEllipse(QPointF(grip_x, grip_y), r, r)
    painter.drawEllipse(QPointF(grip_x - step, grip_y), r, r)
    painter.drawEllipse(QPointF(grip_x, grip_y - step), r, r)
    painter.restore()


def grip_footprint(grip_x: float, grip_y: float, scale: float = 1.0, radius: float = 1.4,
                   spacing: float = 4.2) -> QRectF:
    """Retângulo que os 3 pontos ocupam, com folga (SAMPLE_PAD), nas coordenadas do pintor."""
    reach = (spacing + radius) * scale + SAMPLE_PAD
    tail = radius * scale + SAMPLE_PAD
    return QRectF(grip_x - reach, grip_y - reach, reach + tail, reach + tail)


class GripInk:
    """Tinta da alça de UM widget, decidida pela luminância do que está pintado embaixo dela."""

    def __init__(self, widget: QWidget):
        self._widget = widget
        self._side: Optional[str] = None       # 'light' / 'dark'; None = ainda sem amostra
        self._from_side: Optional[str] = None  # lado de onde a dissolvência em curso parte
        self._mix = 1.0                        # 0..1 da dissolvência (1 = só a tinta atual)
        self._region: Optional[QRectF] = None  # área amostrada, em coordenadas do widget
        self._sampled_at = -1e9
        self._pending = False
        self.sampling = False                  # True durante a amostra: a alça não se pinta na própria foto
        self._anim = QVariantAnimation(widget)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(DURATION_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_mix)

    # --- Leitura ---

    @property
    def side(self) -> Optional[str]:
        return self._side

    def color(self) -> Optional[QColor]:
        """Tinta de agora (no meio da dissolvência, a mistura das duas); None antes da primeira amostra."""
        if self._side is None:
            return None
        to = _INKS[self._side]
        if self._from_side is None or self._mix >= 1.0:
            return QColor(to)
        frm, k = _INKS[self._from_side], self._mix
        return QColor(
            round(frm.red() + (to.red() - frm.red()) * k),
            round(frm.green() + (to.green() - frm.green()) * k),
            round(frm.blue() + (to.blue() - frm.blue()) * k),
        )

    # --- Amostra ---

    def watch(self, region: QRectF) -> None:
        """Chamado a cada quadro em que a alça aparece (`region` em coordenadas do widget). Agenda uma amostra,
        fora da pintura, se ainda não há uma ou se a última envelheceu. Mudar de lugar (redimensionar arrastando)
        não força amostra: o canto do cartão continua o mesmo fundo, e amostrar a cada quadro dobraria a pintura."""
        self._region = QRectF(region)
        stale = time.monotonic() - self._sampled_at >= REFRESH_S
        if (self._side is None or stale) and not self._pending:
            self._pending = True
            QTimer.singleShot(0, self._refresh_later)

    def _refresh_later(self) -> None:
        self._pending = False
        try:
            if self._widget.isVisible():
                self.refresh()
        except RuntimeError:   # o widget foi destruído antes do tique
            pass

    def refresh(self) -> Optional[str]:
        """Amostra agora a área da alça (sem a alça) e atualiza a tinta. Devolve o lado escolhido."""
        if self._region is None:
            return self._side
        rect = self._region.toAlignedRect().intersected(self._widget.rect())
        if rect.isEmpty():
            return self._side
        self.sampling = True
        try:
            image = self._widget.grab(rect).toImage()
        finally:
            self.sampling = False
        self._sampled_at = time.monotonic()
        lum = image_luminance(image)
        if lum is None:   # nada opaco embaixo da alça: mantém o que havia (ou branco, a tinta de sempre)
            self._set_side(self._side or "light")
            return self._side
        side = pick_ink(lum, _LUM["light"], _LUM["dark"], current=self._side, hysteresis=HYSTERESIS)
        self._set_side(side)
        return side

    def _set_side(self, side: str) -> None:
        if side == self._side:
            return
        previous, self._side = self._side, side
        if previous is None or not animations_enabled():
            # Primeira tinta (a alça ainda não foi vista) ou sem animações do Windows: direto
            self._anim.stop()
            self._from_side, self._mix = None, 1.0
        else:
            self._from_side, self._mix = previous, 0.0
            self._anim.stop()
            self._anim.start()
        self._widget.update()

    def _on_mix(self, value) -> None:
        self._mix = float(value)
        if self._mix >= 1.0:
            self._from_side = None
        self._widget.update()


def paint_resize_grip(
    painter: QPainter,
    ink: GripInk,
    grip_x: float,
    grip_y: float,
    alpha: int = 145,
    scale: float = 1.0,
    radius: float = 1.4,
    spacing: float = 4.2,
) -> None:
    """Pinta a alça com a tinta que `ink` mediu embaixo dela (e pede uma amostra nova quando precisa)."""
    if ink.sampling:
        return
    ink.watch(painter.transform().mapRect(grip_footprint(grip_x, grip_y, scale, radius, spacing)))
    color = ink.color()
    if color is None:
        return
    paint_resize_dots(painter, grip_x, grip_y, color, alpha=alpha, scale=scale, radius=radius, spacing=spacing)
