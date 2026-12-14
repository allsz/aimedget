"""
Tipografia das skins mínimas (Clima e Desempenho): Segoe UI Variable (Display nos números grandes, Text nos rótulos),
com a Segoe UI e a fonte do app como reserva, em tamanhos fracionários (12,5 px) sem arredondar o corpo.

`MinFont` desenha numa fonte 4x maior e reduz o pincel: o QFont só aceita px inteiros.
"""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QPointF
from PySide6.QtGui import QFont, QFontMetricsF, QPainter

from app.core import typography

DISPLAY = ("Segoe UI Variable Display", "Segoe UI")
TEXT = ("Segoe UI Variable Text", "Segoe UI")
_OVERSAMPLE = 4.0


class MinFont:
    def __init__(self, px: float, weight: QFont.Weight, families: tuple, tabular: bool = False,
                 spacing_em: float = 0.0):
        self.px = float(px)
        size = max(1, int(round(px * _OVERSAMPLE)))
        self.k = self.px / size
        f = QFont()
        f.setFamilies([*families, typography.APP_FONT_FAMILY])
        f.setPixelSize(size)
        f.setWeight(weight)
        f.setStyleStrategy(QFont.StyleStrategy.PreferQuality | QFont.StyleStrategy.PreferAntialias
                           | QFont.StyleStrategy.NoSubpixelAntialias)
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        if spacing_em:
            f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing_em * size)
        if tabular:
            try:
                f.setFeature(QFont.Tag("tnum"), 1)
            except (AttributeError, TypeError):
                pass
        self.font = f
        fm = QFontMetricsF(f)
        self._fm = fm
        self.ascent = fm.ascent() * self.k
        self.descent = fm.descent() * self.k
        self.cap = fm.capHeight() * self.k

    def width(self, text: str) -> float:
        return self._fm.horizontalAdvance(text) * self.k

    def ink_ascent(self, text: str) -> float:
        """Altura da tinta acima da linha de base (o "actualBoundingBoxAscent" do canvas)."""
        return -self._fm.tightBoundingRect(text).top() * self.k

    def baseline_in_box(self, top: float, line_h: float) -> float:
        """Linha de base de uma linha de altura `line_h` que começa em `top` (meia entrelinha do CSS)."""
        return top + (line_h - (self.ascent + self.descent)) / 2.0 + self.ascent

    def draw(self, p: QPainter, text: str, x: float, baseline: float):
        p.save()
        p.translate(x, baseline)
        p.scale(self.k, self.k)
        p.setFont(self.font)
        p.drawText(QPointF(0.0, 0.0), text)
        p.restore()


@lru_cache(maxsize=64)
def min_font(px: float, weight: int = 600, display: bool = False, tabular: bool = False,
             spacing_em: float = 0.0) -> MinFont:
    return MinFont(round(px, 2), QFont.Weight(weight), DISPLAY if display else TEXT, tabular, spacing_em)
