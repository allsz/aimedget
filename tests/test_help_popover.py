"""Balões do "?": registro completo, cenas que desenham, entrada/saída animadas e o caso sem animações."""

import glob
import os
import re
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from app.core import i18n
from app.hub.components import help_popover as hp
from app.hub.components.help_badge import HelpBadge
from app.hub.components.help_scene_art import GLYPHS, SCENES, build_scene
from app.hub.components.help_scene_kit import STAGE_H, STAGE_W, ScenePlayer, value_at
from app.hub.components.help_scenes import HELP_ENTRIES, entry_for
from app.hub.theme import THEME_DARK, THEME_LIGHT

_app = QApplication.instance() or QApplication([])
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Clock:
    """Relógio falso para o balão (time.perf_counter do módulo)."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, ms: float):
        self.now += ms / 1000.0


_HOSTS: list = []


def _cleanup_hosts():
    """Fecha os balões (sem animação) e destrói as janelas: nada fica batendo no relógio de quadros depois."""
    with patch.object(hp, "animations_enabled", return_value=False):
        while _HOSTS:
            host = _HOSTS.pop()
            for b in host.findChildren(HelpBadge):
                if b.popover() is not None:
                    b.popover().dismiss()
            host.close()
            host.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _host_with_badge(key: str, y: int = 24, size=(440, 560)):
    host = QWidget()
    _HOSTS.append(host)
    host.resize(*size)
    badge = HelpBadge(i18n.t(key), THEME_LIGHT, host, key=key)
    badge.move(40, y)
    host.show()
    return host, badge


class RegistryTests(unittest.TestCase):
    def test_every_entry_has_texts_in_both_languages(self):
        for key, e in HELP_ENTRIES.items():
            for lang in ("pt", "en"):
                table = i18n.TRANSLATIONS[lang]
                self.assertTrue(table.get(e.body_key), f"{key} sem corpo em {lang}")
                self.assertTrue(table.get(e.title_key), f"{key} sem título em {lang}")
                if e.foot_icons:
                    self.assertTrue(table.get(e.foot_key), f"{key} sem rodapé em {lang}")

    def test_entries_point_to_real_scenes_and_glyphs(self):
        for e in HELP_ENTRIES.values():
            if e.scene:
                self.assertIn(e.scene, SCENES)
            for g in e.foot_icons:
                self.assertIn(g, GLYPHS)

    def test_every_help_badge_in_the_app_has_a_registry_entry(self):
        """Todo "?" das páginas passa a chave e a chave está no registro."""
        keys = set()
        for path in glob.glob(os.path.join(ROOT, "app", "**", "*.py"), recursive=True):
            src = open(path, encoding="utf-8").read()
            for line in src.splitlines():
                if "HelpBadge(" in line and "class HelpBadge" not in line and "import" not in line:
                    self.assertIn("key=", line, f"HelpBadge sem key em {path}: {line.strip()}")
            keys |= set(re.findall(r'help_key="(\w+)"', src))
            keys |= set(re.findall(r'HelpBadge\([^\n]*key="(\w+)"', src))
        self.assertGreaterEqual(len(keys), len(HELP_ENTRIES))
        for k in keys:
            self.assertIsNotNone(entry_for(k), f"{k} não está em help_scenes.HELP_ENTRIES")


class SceneTests(unittest.TestCase):
    def test_every_scene_track_points_to_a_piece(self):
        for name in SCENES:
            player = ScenePlayer(build_scene(name, "pt"), THEME_LIGHT)
            pieces = player.pieces()
            for tr in player.scene.tracks:
                self.assertIn(tr[0], pieces, f"cena {name}: trilha de '{tr[0]}' sem peça")

    def test_every_scene_draws_in_light_and_dark(self):
        for theme in (THEME_LIGHT, THEME_DARK):
            for name in SCENES:
                player = ScenePlayer(build_scene(name, "en"), theme)
                img = QImage(int(STAGE_W), int(STAGE_H), QImage.Format.Format_ARGB32)
                img.fill(QColor(0, 0, 0, 0))
                p = QPainter(img)
                for frac in (0.0, 0.5, 1.0):
                    player.render(p, QRectF(0, 0, STAGE_W, STAGE_H), player.dur * frac)
                p.end()
                drawn = sum(1 for x in range(0, int(STAGE_W), 7) for y in range(0, int(STAGE_H), 7)
                            if img.pixelColor(x, y).alpha() > 0)
                self.assertGreater(drawn, 30, f"cena {name} não desenhou nada")

    def test_springs_end_on_target(self):
        for ease in ("morph", "slide", "press", "settle"):
            self.assertAlmostEqual(value_at([(0, 0), (100, 10, ease)], 100), 10, places=3)
            self.assertAlmostEqual(value_at([(0, 0), (100, 10, ease)], 5000), 10, places=3)


class PopoverTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        _cleanup_hosts()

    def setUp(self):
        self.clock = _Clock()
        self._p_time = patch.object(hp.time, "perf_counter", self.clock)
        self._p_time.start()

    def tearDown(self):
        _cleanup_hosts()
        self._p_time.stop()

    def _open(self, key="music_web_compat_help", **kw):
        host, badge = _host_with_badge(key, **kw)
        with patch.object(hp, "animations_enabled", return_value=True):
            badge.show_message()
        return host, badge, badge.popover()

    def _run(self, pop, ms, step=16):
        seen = []
        with patch.object(hp, "animations_enabled", return_value=True):
            for _ in range(int(ms / step)):
                self.clock.advance(step)
                if not pop._timer.isActive():
                    break
                pop._tick()
                seen.append(pop._progress)
        return seen

    def test_click_opens_with_focus_entrance_and_scene(self):
        host, badge, pop = self._open()
        self.assertIsNotNone(pop)
        self.assertEqual(pop._progress, 0.0)
        self.assertTrue(pop.is_animating())
        seen = self._run(pop, hp.ENTER_MS + 40)
        # a entrada anima (não pula) e só cresce
        self.assertGreater(len([v for v in seen if 0.0 < v < 1.0]), 5)
        self.assertEqual(seen, sorted(seen))
        self.assertAlmostEqual(pop._progress, 1.0)
        self.assertTrue(pop.scene_playing())
        host.close()

    def test_scene_plays_twice_then_rests_on_the_final_frame(self):
        host, badge, pop = self._open()
        dur = pop.player.dur
        self._run(pop, hp.SCENE_DELAY_MS + dur * 2 + 200, step=40)
        self.assertFalse(pop.scene_playing())
        self.assertEqual(pop._scene_t, dur)
        self.assertFalse(pop._timer.isActive())       # parado = zero quadros
        # clicar no palco toca de novo
        with patch.object(hp, "animations_enabled", return_value=True):
            sr = pop.stage_rect()
            pop.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, sr.center(), sr.center(),
                                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                            Qt.KeyboardModifier.NoModifier))
        self.assertTrue(pop.scene_playing())
        host.close()

    def test_escape_closes_with_motion_and_badge_forgets_it(self):
        host, badge, pop = self._open()
        self._run(pop, hp.ENTER_MS + 40)
        closed = []
        pop.closed.connect(lambda: closed.append(True))
        with patch.object(hp, "animations_enabled", return_value=True):
            pop.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
        seen = self._run(pop, hp.EXIT_MS + 60)
        self.assertGreater(len([v for v in seen if 0.0 < v < 1.0]), 3)
        self.assertEqual(seen, sorted(seen, reverse=True))
        self.assertEqual(closed, [True])
        self.assertIsNone(badge.popover())
        host.close()

    def test_click_outside_closes(self):
        host, badge, pop = self._open()
        self._run(pop, hp.ENTER_MS + 40)
        outside = QPointF(host.width() - 5, host.height() - 5)
        self.assertFalse(pop.card_rect().contains(outside))
        with patch.object(hp, "animations_enabled", return_value=False):
            pop.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, outside, outside,
                                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                            Qt.KeyboardModifier.NoModifier))
        self.assertIsNone(badge.popover())
        host.close()

    def test_without_animations_everything_is_instant(self):
        host, badge = _host_with_badge("anchor_card_help")
        with patch.object(hp, "animations_enabled", return_value=False):
            badge.show_message()
            pop = badge.popover()
            self.assertEqual(pop._progress, 1.0)
            self.assertFalse(pop.is_animating())
            self.assertEqual(pop._scene_t, pop.player.dur)      # quadro final, sem tocar
            pop.replay()
            self.assertFalse(pop.scene_playing())
            pop.dismiss()
        self.assertIsNone(badge.popover())
        host.close()

    def test_compact_entry_has_no_stage(self):
        host, badge, pop = self._open("skin_switch_help")
        self.assertIsNone(pop.player)
        self.assertEqual(pop.stage_rect().height(), 0)
        host.close()

    def test_card_points_at_the_badge_and_stays_inside_the_window(self):
        host, badge, pop = self._open()
        card = pop.card_rect()
        self.assertTrue(pop.is_below())
        self.assertGreaterEqual(card.left(), hp.SCREEN_MARGIN)
        self.assertLessEqual(card.right(), host.width() - hp.SCREEN_MARGIN)
        bx = badge.geometry().center().x()
        self.assertAlmostEqual(pop._origin.x(), bx, delta=1.0)
        host.close()

    def test_flips_above_when_there_is_no_room_below(self):
        host, badge, pop = self._open(y=520, size=(440, 560))
        self.assertFalse(pop.is_below())
        self.assertLess(pop.card_rect().bottom(), badge.geometry().top())
        host.close()

    def test_theme_change_while_open_repaints(self):
        host, badge, pop = self._open("weather_win_loc_help")
        badge.set_theme(THEME_DARK)
        self.assertIs(pop._theme, THEME_DARK)
        pop.repaint()
        host.close()


class PageThemeTests(unittest.TestCase):
    """Todo "?" de uma página segue o tema do app, inclusive os criados à mão (fora do `_info`)."""

    def test_every_badge_on_every_page_follows_the_theme(self):
        from app.hub.battery_page import BatteryPage
        from app.hub.keylock_page import LockKeysPage
        from app.hub.music_page import MusicPage
        from app.hub.overview_page import OverviewPage
        from app.hub.performance_page import PerformancePage
        from app.hub.weather_page import WeatherPage

        seen = set()
        for cls in (BatteryPage, PerformancePage, MusicPage, LockKeysPage, OverviewPage, WeatherPage):
            page = cls()
            try:
                badges = page.findChildren(HelpBadge)
                self.assertTrue(badges, cls.__name__)
                for theme in (THEME_DARK, THEME_LIGHT):
                    page.set_theme(theme)
                    for badge in badges:
                        self.assertIs(badge._theme, theme, f"{cls.__name__}: {badge._key}")
                        seen.add(badge._key)
            finally:
                page.close()
                page.deleteLater()
        # os dois que ficavam no tema claro
        self.assertIn("battery_sources_help", seen)
        self.assertIn("perf_min_layout_help", seen)


if __name__ == "__main__":
    unittest.main()
