"""
Trocar o tema de um widget (Padrão <-> tema com figurinhas que passam da borda) nunca redimensiona a janela: ela já
nasce com a margem do PIOR tema instalado (`widget_theme.reserved_art_margin`). Redimensionar uma janela translúcida
faz o DWM mostrar o cartão deslocado por um quadro (a "piscada" do tema Exclusivo, às vezes). Vale para todo widget com
temas de figurinhas: Música (Capa Empilhada) e Timer (Padrão e Nothing Dot).
"""

import json
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app.core.config_manager import config_manager
from app.core.widget_theme import MAX_ART_MARGIN, reserved_art_margin
from app.widgets.music.skins import stack_theme
from app.widgets.timer import theme as timer_theme

_app = QApplication.instance() or QApplication(sys.argv)

PEEK = {"stickers": [{"image": "s.png", "anchor": "top-right", "x": -4, "y": -10, "width": 30}]}
BIGGER = {"stickers": [{"image": "s.png", "anchor": "top-left", "x": 0, "y": -20, "width": 40}]}


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = (config_manager.config_dir, config_manager.config_path, config_manager._data)
        config_manager.config_dir = self._tmp.name
        config_manager.config_path = os.path.join(self._tmp.name, "settings.json")
        config_manager._data = config_manager._default_config()
        for loader in self.loaders():
            loader.reset()

    def tearDown(self):
        config_manager.config_dir, config_manager.config_path, config_manager._data = self._old
        for loader in self.loaders():
            loader.reset()
        self._tmp.cleanup()

    @staticmethod
    def loaders():
        return (stack_theme.loader, timer_theme.loader, timer_theme.nothing_loader)

    def install(self, loader, theme_id, data):
        folder = os.path.join(loader.themes_dir(), theme_id)
        os.makedirs(folder, exist_ok=True)
        img = QImage(16, 16, QImage.Format.Format_ARGB32)
        img.fill(QColor("#ff00ff"))
        img.save(os.path.join(folder, "s.png"))
        with open(os.path.join(folder, "theme.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)


class SharedReservationTests(_Isolated):
    def test_no_themes_means_nothing_to_reserve(self):
        self.assertEqual(stack_theme.loader.max_sticker_overflow(148, 148), 0.0)
        self.assertEqual(reserved_art_margin(timer_theme.loader, 148, 148), 0)

    def test_the_worst_installed_theme_sets_the_reservation(self):
        self.install(timer_theme.loader, "a", PEEK)
        small = reserved_art_margin(timer_theme.loader, 148, 148)
        self.assertGreater(small, 0)
        self.install(timer_theme.loader, "b", BIGGER)
        self.assertGreater(reserved_art_margin(timer_theme.loader, 148, 148), small)   # arquivo novo: recalcula

    def test_free_room_is_discounted_scale_applied_and_capped(self):
        self.install(timer_theme.loader, "a", PEEK)
        base = reserved_art_margin(timer_theme.loader, 148, 148)
        self.assertEqual(reserved_art_margin(timer_theme.loader, 148, 148, free=8), base - 8)
        self.assertGreater(reserved_art_margin(timer_theme.loader, 148, 148, k=2.0), base)
        self.install(timer_theme.loader, "huge", {"stickers": [{"image": "s.png", "anchor": "top-left", "y": -500,
                                                                  "width": 200}]})
        self.assertEqual(reserved_art_margin(timer_theme.loader, 148, 148), MAX_ART_MARGIN)

    def test_each_loader_only_sees_its_own_themes(self):
        self.install(timer_theme.loader, "a", PEEK)
        self.assertEqual(stack_theme.loader.max_sticker_overflow(490, 240), 0.0)
        self.assertEqual(timer_theme.nothing_loader.max_sticker_overflow(148, 148), 0.0)

    def test_broken_theme_files_are_ignored(self):
        folder = os.path.join(timer_theme.loader.themes_dir(), "broken")
        os.makedirs(folder)
        with open(os.path.join(folder, "theme.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(timer_theme.loader.max_sticker_overflow(148, 148), 0.0)


class WindowNeverResizesOnThemeSwitchTests(_Isolated):
    def _switch_back_and_forth(self, skin, loader, theme_id="peek"):
        sizes = {skin.size()}
        for target in (theme_id, "default", theme_id, "default"):
            loader.set_active(target)
            skin.reload_skin_theme()
            sizes.add(skin.size())
        return sizes

    def test_timer_default_skin(self):
        from app.widgets.timer.skins.windows_skin import WindowsTimerSkin
        self.install(timer_theme.loader, "peek", PEEK)
        skin = WindowsTimerSkin()
        self.addCleanup(skin.close)
        self.assertEqual(len(self._switch_back_and_forth(skin, timer_theme.loader)), 1)
        self.assertGreater(skin.art_margin, 0)

    def test_timer_nothing_dot_skin(self):
        from app.widgets.timer.skins.nothing_dot_skin import NothingDotTimerSkin
        self.install(timer_theme.nothing_loader, "peek", PEEK)
        skin = NothingDotTimerSkin()
        self.addCleanup(skin.close)
        self.assertEqual(len(self._switch_back_and_forth(skin, timer_theme.nothing_loader)), 1)

    def test_music_stacked_cover(self):
        from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin
        self.install(stack_theme.loader, "peek", PEEK)
        skin = CapaEmpilhadaSkin(scale=0.5)
        skin.timer.stop()
        self.addCleanup(skin.close)
        self.assertEqual(len(self._switch_back_and_forth(skin, stack_theme.loader)), 1)

    def test_square_stays_put_when_the_window_has_the_reserved_room(self):
        from app.widgets.timer.skins.windows_skin import WindowsTimerSkin
        self.install(timer_theme.loader, "peek", PEEK)
        skin = WindowsTimerSkin()
        self.addCleanup(skin.close)
        skin.move(300, 200)
        origin = skin.square_origin()
        timer_theme.loader.set_active("peek")
        skin.reload_skin_theme()
        self.assertEqual(skin.square_origin(), origin)
        self.assertEqual(skin.square_side(), 164)


if __name__ == "__main__":
    unittest.main()
