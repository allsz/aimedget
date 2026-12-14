"""Tema por página no Hub: a troca refaz o estilo só do sidebar e da página visível; as outras recebem ao abrir ou,
depois da dissolvência, uma por vez. A janela fica com a folha fixa (só a fonte) e nunca a troca."""

import unittest
from unittest import mock

from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QFrame

from app.hub.components.message_dialog import MessageDialog
from app.hub.hub_window import STYLE_CATCHUP_DELAY_MS, AimedgetHubWindow
from app.hub.theme import HUB_BASE_STYLESHEET, THEME_DARK, THEME_LIGHT, get_hub_stylesheet
from test_autumn_theme import _keep_config
from test_vblank_clock import run_loop

_app = QApplication.instance() or QApplication([])


class HubThemePagesTests(unittest.TestCase):
    def setUp(self):
        _keep_config(self)
        self.win = AimedgetHubWindow()
        self.win.resize(1020, 760)
        self.win.show()
        run_loop(50)
        self.win._apply_theme(THEME_DARK)
        run_loop(STYLE_CATCHUP_DELAY_MS + 1200)
        self.addCleanup(self._close)

    def _close(self):
        self.win.hide()
        self.win.deleteLater()

    def _pages(self):
        return [self.win.stack.widget(i) for i in range(self.win.stack.count())]

    def test_switch_styles_only_the_sidebar_and_the_visible_page_right_away(self):
        win = self.win
        calls = []
        for page in self._pages():
            real = page.set_theme
            page.set_theme = lambda theme, real=real, page=page: (calls.append(page), real(theme))
        win._apply_theme(THEME_LIGHT)
        qss = get_hub_stylesheet(THEME_LIGHT)
        self.assertEqual(win.styleSheet(), HUB_BASE_STYLESHEET)          # a janela nunca troca a dela
        self.assertEqual(win.sidebar.styleSheet(), qss)
        self.assertEqual(win.stack.currentWidget().styleSheet(), qss)
        self.assertEqual(calls, [win.stack.currentWidget()])
        self.assertEqual(len(win.pending_theme_pages()), len(self._pages()) - 1)

    def test_hidden_pages_catch_up_one_at_a_time_after_the_fade(self):
        win = self.win
        win._apply_theme(THEME_LIGHT)
        run_loop(STYLE_CATCHUP_DELAY_MS - 200)
        self.assertEqual(len(win.pending_theme_pages()), len(self._pages()) - 1)   # nada durante a dissolvência
        counts = []
        for _ in range(40):
            run_loop(25)
            counts.append(len(win.pending_theme_pages()))
            if not counts[-1]:
                break
        self.assertEqual(counts[-1], 0)
        self.assertTrue(all(b >= a - 1 for a, b in zip(counts, counts[1:])))   # no máximo uma por vez
        for page in self._pages():
            self.assertEqual(page.styleSheet(), get_hub_stylesheet(THEME_LIGHT))

    def test_opening_a_pending_page_styles_it_before_it_shows(self):
        win = self.win
        win._apply_theme(THEME_LIGHT)
        seen = []
        win.stack.currentChanged.connect(lambda _i: seen.append(win.stack.currentWidget().styleSheet()))
        win.sidebar.select_page("battery")
        self.assertEqual(seen[-1], get_hub_stylesheet(THEME_LIGHT))

    def test_a_newer_switch_wins_over_an_older_catch_up(self):
        win = self.win
        win._apply_theme(THEME_LIGHT)
        run_loop(STYLE_CATCHUP_DELAY_MS + 80)          # a fila da troca clara já começou
        win._apply_theme(THEME_DARK)
        run_loop(STYLE_CATCHUP_DELAY_MS + 1200)
        self.assertEqual(win.pending_theme_pages(), [])
        for page in self._pages():
            self.assertEqual(page.styleSheet(), get_hub_stylesheet(THEME_DARK))

    def test_a_page_styled_on_its_own_paints_the_theme_cards(self):
        """Sem a folha na janela, o cartão da página ainda pinta a cor do tema (a folha da página basta)."""
        win = self.win
        win._apply_theme(THEME_LIGHT)
        win.sidebar.select_page("gen")
        run_loop(400)
        page = win.stack.currentWidget()
        card = next(f for f in page.findChildren(QFrame) if f.property("class") == "HubCard" and f.isVisible())
        img = card.grab().toImage()
        self.assertEqual(QColor(img.pixel(QPoint(img.width() // 2, 3))).name(), QColor(THEME_LIGHT.panel).name())

    def test_sidebar_and_shell_look_as_before(self):
        """Como sempre foi: o sidebar não pinta fundo (mostra o `bg` da janela, sem borda). E a foto do miolo, usada
        pela dissolvência e pela troca de destaque, sai com o `bg` do tema sem a folha na janela."""
        win = self.win
        for theme in (THEME_LIGHT, THEME_DARK):
            win._apply_theme(theme)
            run_loop(100)
            screen = win.grab().toImage()
            shell = win.shell.grab().toImage()
            for img in (screen, shell):
                for x in (100, 199):   # meio e borda direita do sidebar
                    self.assertEqual(QColor(img.pixel(QPoint(x, img.height() - 40))).name(), QColor(theme.bg).name())

    def test_message_dialog_carries_the_hub_sheet_even_as_a_child_of_the_window(self):
        dialog = MessageDialog(self.win, THEME_LIGHT, "t", "x", "question", yes="Sim", no="Não")
        try:
            self.assertIn(get_hub_stylesheet(THEME_LIGHT), dialog.styleSheet())
        finally:
            dialog.deleteLater()

    def test_quitting_stops_the_catch_up(self):
        win = self.win
        win._apply_theme(THEME_LIGHT)
        with mock.patch.object(win, "_quitting", True):
            run_loop(STYLE_CATCHUP_DELAY_MS + 300)
        self.assertEqual(len(win.pending_theme_pages()), len(self._pages()) - 1)


if __name__ == "__main__":
    unittest.main()
