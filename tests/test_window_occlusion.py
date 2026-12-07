"""Testes do WindowOcclusionWatcher (geometria pura, vigia compartilhado e contrato polimórfico nos widgets)."""

import sys
import time
import unittest

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from app.core.window_occlusion import (
    WindowOcclusionWatcher,
    clip_rect,
    evaluate_win32_occlusion,
    is_rect_covered,
    occlusion_supported,
)


class OcclusionGeometryTests(unittest.TestCase):
    def test_single_full_cover(self):
        self.assertTrue(is_rect_covered((100, 100, 300, 300), [(0, 0, 1920, 1080)]))

    def test_partial_cover_leaves_widget_visible(self):
        # 1 px visível à direita -> não está 100% coberto
        self.assertFalse(is_rect_covered((100, 100, 300, 300), [(0, 0, 299, 1080)]))

    def test_split_screen_two_windows_cover_together(self):
        target = (800, 200, 1100, 450)
        left = (0, 0, 960, 1080)
        right = (960, 0, 1920, 1080)
        self.assertTrue(is_rect_covered(target, [left, right]))

    def test_split_screen_with_1px_gap_is_not_covered(self):
        target = (800, 200, 1100, 450)
        left = (0, 0, 959, 1080)
        right = (960, 0, 1920, 1080)
        self.assertFalse(is_rect_covered(target, [left, right]))

    def test_empty_target_is_never_covered(self):
        self.assertFalse(is_rect_covered((100, 100, 100, 200), [(0, 0, 1920, 1080)]))
        self.assertFalse(is_rect_covered((100, 200, 50, 300), [(0, 0, 1920, 1080)]))

    def test_clip_rect_handles_edge_widget_shadow_overhang(self):
        # Widget perto da borda direita (1920) com sombra vazando até 1933
        clipped = clip_rect((1705, 237, 1933, 420), (0, 0, 1920, 1200))
        self.assertEqual(clipped, (1705, 237, 1920, 420))
        self.assertTrue(is_rect_covered(clipped, [(0, 0, 1920, 1200)]))


class _FakeWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.events: list[bool] = []
        self._occ = False

    def is_occluded(self) -> bool:
        return self._occ

    def set_occluded(self, occluded: bool):
        self._occ = bool(occluded)
        self.events.append(self._occ)


class OcclusionWatcherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_watcher_lifecycle_and_transitions(self):
        occluded_flag = [False]
        watcher = WindowOcclusionWatcher(
            evaluator=lambda targets: {h: occluded_flag[0] for h in targets},
            rect_provider=lambda _w, _h: (100, 100, 300, 300),
            force_enable=True,
        )
        w = _FakeWidget()
        w.show()
        self.app.processEvents()
        try:
            self.assertFalse(watcher.is_running())
            watcher.register(w)
            self.assertTrue(watcher.is_running())
            self.assertEqual(watcher.registered_count(), 1)

            watcher.check_now()
            self.assertEqual(w.events, [])   # já começou visível: sem evento redundante

            occluded_flag[0] = True
            watcher.check_now()
            watcher.check_now()              # repetido: não dispara de novo
            self.assertEqual(w.events, [True])
            self.assertTrue(w.is_occluded())

            # Interação direta acorda imediatamente
            watcher.mark_visible(w)
            self.assertEqual(w.events, [True, False])
            self.assertFalse(w.is_occluded())

            watcher.unregister(w)
            self.assertFalse(watcher.is_running())
            self.assertEqual(watcher.registered_count(), 0)
        finally:
            w.close()
            w.deleteLater()

    def test_polymorphic_occlusion_contract_on_all_widget_bases(self):
        from app.widgets.music.skins.vinyl_skin import VinylMusicSkin
        from app.widgets.timer.skins.windows_skin import WindowsTimerSkin
        from app.widgets.weather.weather_card import WeatherCard

        wcard = WeatherCard(scale=0.7, desktop_mode=False)
        wcard.state.skin_id = "glass"
        vinyl = VinylMusicSkin(scale=0.5)
        timer = WindowsTimerSkin()
        try:
            # 1. FloatingCard (WeatherCard)
            wcard.show()
            self.app.processEvents()
            self.assertFalse(wcard.is_occluded())
            wcard.set_occluded(True)
            self.assertTrue(wcard.is_occluded())
            self.assertFalse(wcard._clock.isActive())
            wcard.set_occluded(False)
            self.assertFalse(wcard.is_occluded())
            if wcard._needs_frames():
                self.assertTrue(wcard._clock.isActive())

            # 2. BaseMusicSkin (VinylMusicSkin)
            vinyl.show()
            vinyl.is_playing = True
            vinyl.duration = 200.0
            vinyl.current_time = 10.0
            self.app.processEvents()
            self.assertTrue(vinyl.timer.isActive())
            vinyl.set_occluded(True)
            self.assertTrue(vinyl.is_occluded())
            self.assertFalse(vinyl.timer.isActive())
            time.sleep(0.05)
            vinyl.set_occluded(False)
            self.assertFalse(vinyl.is_occluded())
            self.assertTrue(vinyl.timer.isActive())
            self.assertGreater(vinyl.current_time, 10.02)

            # 3. BaseTimerSkin (WindowsTimerSkin)
            timer.show()
            self.app.processEvents()
            self.assertFalse(timer.is_occluded())
            timer.set_occluded(True)
            self.assertTrue(timer.is_occluded())
            timer.set_occluded(False)
            self.assertFalse(timer.is_occluded())
        finally:
            for w in (wcard, vinyl, timer):
                w.hide()
                w.deleteLater()

    @pytest.mark.native
    def test_win32_real_opaque_vs_translucent_cover(self):
        if not occlusion_supported():
            self.skipTest("Requer Windows real (não offscreen)")
        back = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        back.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        back.setGeometry(200, 200, 160, 120)
        cover = QWidget(None, Qt.WindowType.Window)
        cover.setGeometry(120, 120, 400, 320)
        try:
            back.show()
            cover.show()
            cover.raise_()
            for _ in range(5):
                self.app.processEvents()
                time.sleep(0.02)
            bh = int(back.winId())
            rect = (210, 210, 350, 310)
            # Janela opaca por cima cobre completamente
            self.assertTrue(evaluate_win32_occlusion({bh: rect})[bh])
            # Janela semitransparente NÃO conta como cobertura
            cover.setWindowOpacity(0.5)
            self.app.processEvents()
            time.sleep(0.02)
            self.assertFalse(evaluate_win32_occlusion({bh: rect})[bh])
            # Opaca novamente, mas movida para o lado -> não cobre
            cover.setWindowOpacity(1.0)
            cover.move(700, 120)
            self.app.processEvents()
            time.sleep(0.02)
            self.assertFalse(evaluate_win32_occlusion({bh: rect})[bh])
        finally:
            cover.close()
            back.close()
            cover.deleteLater()
            back.deleteLater()


if __name__ == "__main__":
    unittest.main()
