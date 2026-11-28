"""Rolagem das páginas do Hub: a faixa da barra fica reservada, então a largura do conteúdo nunca pula."""

import sys
import unittest

from PySide6.QtWidgets import QApplication, QWidget

from app.hub.base_page import HubScrollArea


class HubScrollAreaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _area(self):
        area = HubScrollArea()
        area.setWidgetResizable(True)
        content = QWidget()
        area.setWidget(content)
        area.resize(360, 400)
        area.show()
        QApplication.processEvents()
        return area, content

    def test_width_does_not_jump_when_the_page_starts_to_fit(self):
        """A galeria recolhendo fazia a página caber: a barra sumia e todos os cartões cresciam 6 px de uma vez."""
        area, content = self._area()
        content.setMinimumHeight(1200)        # não cabe: tem o que rolar
        QApplication.processEvents()
        long_width = content.width()
        content.setMinimumHeight(100)         # passou a caber
        QApplication.processEvents()
        self.assertEqual(content.width(), long_width)
        area.close()

    def test_bar_is_disabled_only_when_there_is_nothing_to_scroll(self):
        area, content = self._area()
        bar = area.verticalScrollBar()
        content.setMinimumHeight(100)
        QApplication.processEvents()
        self.assertFalse(bar.isEnabled())     # o tema some com o puxador desativado
        content.setMinimumHeight(1200)
        QApplication.processEvents()
        self.assertTrue(bar.isEnabled())
        area.close()


if __name__ == "__main__":
    unittest.main()
