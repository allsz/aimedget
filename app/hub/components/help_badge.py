"""
HelpBadge: um "?" pequeno e discreto que guarda uma explicação sem ocupar espaço na página.
Só no clique, abre o balão ilustrado (`help_popover.py`): cena animada, título, texto e rodapé opcional, vindos do
registro `help_scenes.py` pela chave do "?" (`key`). Esc ou clique fora fecha.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton

from app.hub.theme import HubTheme, THEME_LIGHT


class HelpBadge(QAbstractButton):
    SIZE = 16

    def __init__(self, text: str = "", theme: HubTheme = THEME_LIGHT, parent=None, *, key: str = ""):
        super().__init__(parent)
        self._theme = theme
        self._text = ""
        self._key = key
        self._popover = None
        self._pm: QPixmap | None = None
        self._pm_key: tuple | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.clicked.connect(self.show_message)
        self.set_text(text)

    @property
    def key(self) -> str:
        return self._key

    def set_text(self, text: str):
        self._text = text
        self.setAccessibleName("?")
        self.setAccessibleDescription(text)

    def text_message(self) -> str:
        return self._text

    def popover(self):
        return self._popover

    def show_message(self):
        """Abre o balão (no clique). Sem texto nem item no registro, não faz nada."""
        from app.hub.components.help_popover import HelpPopover
        from app.hub.components.help_scenes import entry_for

        entry = entry_for(self._key)
        if entry is None and not self._text:
            return
        if self._popover is not None:
            return
        host = self.window()
        if host is None or host is self:
            return
        pop = HelpPopover(host, self, entry, body=self._text, theme=self._theme)
        pop.closed.connect(self._on_closed)
        self._popover = pop
        pop.open_animated()
        self.update()

    def close_message(self):
        if self._popover is not None:
            self._popover.dismiss()

    def _on_closed(self):
        self._popover = None
        self.update()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        if self._popover is not None:
            self._popover.set_theme(theme)
        self.update()

    def hideEvent(self, event):
        # a página saiu de cena: o balão vai junto
        if self._popover is not None:
            self._popover.dismiss()
        super().hideEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(self.SIZE, self.SIZE)

    def paintEvent(self, _event):
        active = self.underMouse() or self.hasFocus() or self._popover is not None
        color_hex = self._theme.accent if active else self._theme.mute
        dpr = self.devicePixelRatioF() or 1.0
        key = (dpr, color_hex, self.font().family())
        if self._pm is None or self._pm_key != key:
            px = max(1, round(self.SIZE * dpr))
            pm = QPixmap(px, px)
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            qp = QPainter(pm)
            qp.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = QColor(color_hex)
            qp.setPen(QPen(color, 1.2))
            qp.setBrush(Qt.BrushStyle.NoBrush)
            qp.drawEllipse(QRectF(0.6, 0.6, self.SIZE - 1.2, self.SIZE - 1.2))
            f = QFont(self.font())
            f.setPixelSize(10)
            f.setWeight(QFont.Weight.DemiBold)
            qp.setFont(f)
            qp.drawText(QRectF(0.0, 0.0, float(self.SIZE), float(self.SIZE)), Qt.AlignmentFlag.AlignCenter, "?")
            qp.end()
            self._pm = pm
            self._pm_key = key
        p = QPainter(self)
        p.drawPixmap(0, 0, self._pm)
        p.end()
