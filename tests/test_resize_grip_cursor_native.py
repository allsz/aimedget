"""Alça de redimensionar: o Windows recebe o cursor diagonal mesmo quando o Qt só manda a seta (estado visto depois do
menu de contexto + "Tamanho padrão" na Capa Empilhada)."""

import ctypes
import time
import unittest
from ctypes import wintypes

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication

from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin

_app = QApplication.instance() or QApplication([])
_user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None


class _CursorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hCursor", wintypes.HANDLE),
                ("pt", wintypes.POINT)]


def _current_cursor():
    info = _CursorInfo()
    info.cbSize = ctypes.sizeof(_CursorInfo)
    _user32.GetCursorInfo(ctypes.byref(info))
    return info.hCursor


def _pump(n=5):
    for _ in range(n):
        _app.processEvents()
        time.sleep(0.02)


@pytest.mark.native
@unittest.skipIf(_user32 is None, "só no Windows")
class ResizeGripCursorNative(unittest.TestCase):
    def test_grip_shows_resize_cursor_even_when_qt_sends_the_arrow(self):
        _user32.LoadCursorW.restype = wintypes.HANDLE
        diagonal = _user32.LoadCursorW(None, ctypes.c_void_p(32642))
        skin = CapaEmpilhadaSkin(scale=0.5)
        self.addCleanup(skin.close)
        screen = QGuiApplication.screens()[-1].availableGeometry()
        skin.move(screen.left() + 40, screen.top() + 40)
        skin.show()
        skin.raise_()
        _pump(15)
        # O Qt só manda a seta: o cursor que aparece vem do Windows (WM_SETCURSOR respondido pela alça)
        skin.handle_resize_hover = lambda pos: False
        skin.setCursor(Qt.CursorShape.ArrowCursor)
        grip = skin.mapToGlobal(skin.get_resize_grip_rect().center().toPoint())
        for i in range(6):
            QCursor.setPos(QPoint(grip.x() - 20 + i * 4, grip.y() - 20 + i * 4))
            _pump(3)
        QCursor.setPos(grip)
        _pump(8)
        if QApplication.widgetAt(grip) is not skin:
            self.skipTest("outra janela cobre a alça do teste")
        self.assertEqual(_current_cursor(), diagonal)

    def test_cursor_is_left_alone_off_the_grip(self):
        skin = CapaEmpilhadaSkin(scale=0.5)
        self.addCleanup(skin.close)
        screen = QGuiApplication.screens()[-1].availableGeometry()
        skin.move(screen.left() + 40, screen.top() + 40)
        skin.show()
        skin.raise_()
        _pump(15)
        center = skin.mapToGlobal(skin.card_rect().center().toPoint())
        self.assertFalse(skin.is_in_resize_grip(skin.mapFromGlobal(center)))
        diagonal = _user32.LoadCursorW(None, ctypes.c_void_p(32642))
        QCursor.setPos(center)
        _pump(8)
        self.assertNotEqual(_current_cursor(), diagonal)


if __name__ == "__main__":
    unittest.main()
