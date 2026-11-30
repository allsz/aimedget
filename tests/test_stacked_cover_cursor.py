"""Capa Empilhada: a mãozinha (cursor de arrastar) sobre a capa volta depois de soltar a capa fora dela."""

import unittest

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin

_app = QApplication.instance() or QApplication([])


class StackedCoverCursorTests(unittest.TestCase):
    def setUp(self):
        self.skin = CapaEmpilhadaSkin(scale=0.5)
        self.skin.show()

    def tearDown(self):
        self.skin.close()

    def _event(self, kind, pos, button=Qt.MouseButton.NoButton, buttons=Qt.MouseButton.NoButton):
        return QMouseEvent(kind, pos, self.skin.mapToGlobal(pos.toPoint()), button, buttons,
                           Qt.KeyboardModifier.NoModifier)

    def test_hand_shows_on_cover_hover(self):
        c = self.skin.rect_cover_drag.center()
        self.skin.mouseMoveEvent(self._event(QEvent.Type.MouseMove, c))
        self.assertEqual(self.skin.cursor().shape(), Qt.CursorShape.OpenHandCursor)

    def test_hand_returns_after_releasing_the_cover_outside_it(self):
        c = self.skin.rect_cover_drag.center()
        away = QPointF(c.x() + 400, c.y())
        left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        self.skin.mouseMoveEvent(self._event(QEvent.Type.MouseMove, c))
        self.skin.mousePressEvent(self._event(QEvent.Type.MouseButtonPress, c, left, left))
        self.skin.mouseMoveEvent(self._event(QEvent.Type.MouseMove, QPointF(c.x() - 60, c.y()), none, left))
        self.skin.mouseReleaseEvent(self._event(QEvent.Type.MouseButtonRelease, away, left, none))
        self.assertEqual(self.skin.cursor().shape(), Qt.CursorShape.ArrowCursor)
        self.skin.mouseMoveEvent(self._event(QEvent.Type.MouseMove, c))
        self.assertEqual(self.skin.cursor().shape(), Qt.CursorShape.OpenHandCursor)

    def test_hand_returns_after_the_cursor_was_reset_with_hover_kept(self):
        # Fechar o menu de contexto zera o cursor mas não o hover
        c = self.skin.rect_cover_drag.center()
        self.skin.mouseMoveEvent(self._event(QEvent.Type.MouseMove, c))
        self.skin.setCursor(Qt.CursorShape.ArrowCursor)
        self.skin.mouseMoveEvent(self._event(QEvent.Type.MouseMove, QPointF(c.x() + 1, c.y())))
        self.assertEqual(self.skin.cursor().shape(), Qt.CursorShape.OpenHandCursor)


if __name__ == "__main__":
    unittest.main()
