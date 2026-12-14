"""
De que lado do monitor está a barra de tarefas: o sentido da entrada ao abrir o app e da saída ao encerrar.

O app "mora" na bandeja: ao abrir, os widgets saem da barra; ao encerrar, voltam para ela (estilo 01 "Sweep da
bandeja" de `mockups/app-start-quit-motion.html`). O lado vem da área útil do monitor do widget: a borda em que
`availableGeometry` fica mais curta que `geometry` é a da barra. Barra que se esconde sozinha não desconta área útil:
aí vale a posição da barra principal que o Windows informa (ABM_GETTASKBARPOS); sem ela, embaixo.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QPoint
from PySide6.QtGui import QGuiApplication

Side = tuple[int, int]   # vetor unitário para a barra: (0, 1) = embaixo, (0, -1) = em cima, (-1, 0) / (1, 0) = lados

BOTTOM: Side = (0, 1)
_ABM_GETTASKBARPOS = 0x00000005
_EDGES: dict[int, Side] = {0: (-1, 0), 1: (0, -1), 2: (1, 0), 3: (0, 1)}   # ABE_LEFT, ABE_TOP, ABE_RIGHT, ABE_BOTTOM


class _APPBARDATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uCallbackMessage", wintypes.UINT),
                ("uEdge", wintypes.UINT), ("rc", wintypes.RECT), ("lParam", wintypes.LPARAM)]


def _appbar_side() -> Side | None:
    """Lado da barra principal segundo o Windows (vale também com ela escondida). None fora do Windows ou se falhar."""
    if sys.platform != "win32":
        return None
    try:
        data = _APPBARDATA()
        data.cbSize = ctypes.sizeof(_APPBARDATA)
        if not ctypes.windll.shell32.SHAppBarMessage(_ABM_GETTASKBARPOS, ctypes.byref(data)):
            return None
        return _EDGES.get(int(data.uEdge))
    except Exception:
        return None


def screen_side(screen) -> Side:
    """Lado da barra de tarefas no monitor `screen` (QScreen)."""
    if screen is not None:
        geo, avail = screen.geometry(), screen.availableGeometry()
        insets = (((-1, 0), avail.left() - geo.left()), ((0, -1), avail.top() - geo.top()),
                  ((1, 0), geo.right() - avail.right()), ((0, 1), geo.bottom() - avail.bottom()))
        side, size = max(insets, key=lambda item: item[1])
        if size > 0:
            return side
    return _appbar_side() or BOTTOM


def widget_side(widget) -> Side:
    """Lado da barra no monitor onde o widget repousa (o centro da janela na posição de repouso)."""
    rest = widget.rest_pos() if hasattr(widget, "rest_pos") else widget.pos()
    center = QPoint(rest.x() + widget.width() // 2, rest.y() + widget.height() // 2)
    screen = QGuiApplication.screenAt(center) or widget.screen() or QGuiApplication.primaryScreen()
    return screen_side(screen)
