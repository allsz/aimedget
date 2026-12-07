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

    def test_solid_themes_use_palette_for_native_blit_and_autumn_uses_transparent_backdrop(self):
        """Temas sólidos pintam o fundo da QScrollArea via QPalette + autoFillBackground para manter o blit nativo
        do Qt; Outono desliga o autoFill para o DotField aparecer atrás, e voltar ao sólido restaura o blit."""
        from PySide6.QtGui import QColor, QPalette
        from app.hub.base_page import BaseHubPage
        from app.hub.theme import THEME_AUTUMN_DARK, THEME_DARK, THEME_LIGHT, THEME_TRUE_DARK, get_hub_stylesheet

        page = BaseHubPage("Teste", "", theme=THEME_TRUE_DARK)
        try:
            for theme in (THEME_TRUE_DARK, THEME_LIGHT, THEME_DARK):
                qss = get_hub_stylesheet(theme)
                self.assertNotIn(f"QScrollArea {{\n        background-color:", qss)
                page.setStyleSheet(qss)
                page.set_theme(theme)
                for w in (page.scroll, page.scroll.viewport(), page.content_widget):
                    self.assertTrue(w.autoFillBackground())
                    self.assertEqual(w.palette().color(QPalette.ColorRole.Window).name(), QColor(theme.bg).name())

            # Troca para Outono (fundo vivo transparente)
            page.setStyleSheet(get_hub_stylesheet(THEME_AUTUMN_DARK))
            page.set_theme(THEME_AUTUMN_DARK)
            for w in (page.scroll, page.scroll.viewport(), page.content_widget):
                self.assertFalse(w.autoFillBackground())

            # Volta para sólido: restaura autoFillBackground e cor do tema
            page.setStyleSheet(get_hub_stylesheet(THEME_TRUE_DARK))
            page.set_theme(THEME_TRUE_DARK)
            for w in (page.scroll, page.scroll.viewport(), page.content_widget):
                self.assertTrue(w.autoFillBackground())
                self.assertEqual(w.palette().color(QPalette.ColorRole.Window).name(), QColor(THEME_TRUE_DARK.bg).name())
        finally:
            page.close()
            page.deleteLater()


if __name__ == "__main__":
    unittest.main()
