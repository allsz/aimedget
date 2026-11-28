"""Troca de modo do Timer: os números entram com o pop-in da temperatura do Clima, só na troca de modo."""

import sys
import time
import unittest
from unittest import mock

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.widgets.timer.mode_motion import ModeChange
from app.widgets.timer.skins import base_skin
from app.widgets.weather import motion as mo


class ModeChangeRuleTests(unittest.TestCase):
    def test_from_the_first_different_digit_to_the_end_like_the_weather(self):
        change = ModeChange()
        # Temporizador "00:05:00" -> Cronômetro "00:00:00" (MM:SS:cc): o 1º caractere diferente é o 5º
        change.start("timer", 300.0, 1.0, "TEMPORIZADOR", "stopwatch", 0.0, 0.0, "CRONÔMETRO", now=10.0)
        for key, i in (("minutes", 0), ("minutes", 1), ("seconds", 0)):
            self.assertEqual(change.char_state(key, i, 10.0), (0.0, 1.0))      # iguais antes dele: parados
        dy, op = change.char_state("seconds", 1, 10.0)
        self.assertEqual((dy, op), (mo.DIGIT_DISTANCE, 0.0))                     # começa embaixo e invisível
        self.assertEqual(change.starts["seconds"][1], 10.0)
        self.assertEqual(change.starts["centis"], [10.0 + mo.DIGIT_STAGGER, 10.0 + 2 * mo.DIGIT_STAGGER])
        done = 10.0 + 2 * mo.DIGIT_STAGGER + mo.DIGIT_DUR
        self.assertEqual(change.char_state("centis", 1, done), (0.0, 1.0))      # assenta limpo
        self.assertFalse(change.busy(done + 2 * mo.TEXT_SWAP_DUR))

    def test_label_leaves_up_and_the_new_one_comes_from_below(self):
        change = ModeChange()
        change.start("timer", 300.0, 1.0, "TEMPORIZADOR", "alarm", 27000.0, 1.0, "ALARME", now=0.0)
        text, dy, op = change.label_state(mo.TEXT_SWAP_DUR * 0.5)
        self.assertEqual(text, "TEMPORIZADOR")
        self.assertLess(dy, 0.0)
        text, dy, op = change.label_state(mo.TEXT_SWAP_DUR * 1.5)
        self.assertEqual(text, "ALARME")
        self.assertGreater(dy, 0.0)
        self.assertIsNone(change.label_state(mo.TEXT_SWAP_DUR * 2.0))


class SkinModeChangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _skins(self):
        from app.widgets.timer.skins.nothing_dot_skin import NothingDotTimerSkin
        from app.widgets.timer.skins.windows_skin import WindowsTimerSkin
        return WindowsTimerSkin, NothingDotTimerSkin

    def _switch(self, skin):
        """Como o controller faz: muda `mode` antes e depois manda o estado."""
        skin.mode = "stopwatch"
        skin.set_time_state(0.0, False, "stopwatch")

    def test_switching_mode_animates_then_settles(self):
        for cls in self._skins():
            with self.subTest(skin=cls.__name__), mock.patch.object(base_skin, "animations_enabled", return_value=True):
                skin = cls()
                skin.set_time_state(300.0, False, "timer")
                skin.show()
                QTest.qWait(20)
                self._switch(skin)
                digit_fx, label_fx = skin.mode_change_fx()
                self.assertIsNotNone(digit_fx)                     # anima: não pula para o lugar
                self.assertIsNotNone(label_fx)
                dy, op = digit_fx("seconds", 1)
                self.assertGreater(dy, 0.0)
                self.assertLess(op, 1.0)
                QTest.qWait(int((2 * mo.DIGIT_STAGGER + mo.DIGIT_DUR) * 1000) + 120)
                self.assertEqual(skin.mode_change_fx(), (None, None))   # termina limpo
                self.assertFalse(skin._mode_clock.isActive())
                skin.close()

    def test_counting_in_the_same_mode_does_not_pop(self):
        _windows, nothing = self._skins()
        with mock.patch.object(base_skin, "animations_enabled", return_value=True):
            skin = nothing()
            skin.set_time_state(300.0, True, "timer")
            skin.show()
            QTest.qWait(20)
            skin.set_time_state(299.0, True, "timer")                  # um segundo a menos: nada sobe
            self.assertEqual(skin.mode_change_fx(), (None, None))
            skin.close()

    def test_without_windows_animations_the_change_is_instant(self):
        for cls in self._skins():
            with self.subTest(skin=cls.__name__), mock.patch.object(base_skin, "animations_enabled",
                                                                    return_value=False):
                skin = cls()
                skin.set_time_state(300.0, False, "timer")
                skin.show()
                QTest.qWait(20)
                self._switch(skin)
                self.assertEqual(skin.mode_change_fx(), (None, None))
                skin.close()

    def test_paints_mid_animation_without_errors(self):
        from PySide6.QtGui import QImage
        for cls in self._skins():
            with self.subTest(skin=cls.__name__), mock.patch.object(base_skin, "animations_enabled", return_value=True):
                skin = cls()
                skin.set_time_state(300.0, False, "timer")
                skin.show()
                QTest.qWait(20)
                self._switch(skin)
                t0 = time.perf_counter()
                while time.perf_counter() - t0 < 0.12:
                    QTest.qWait(10)
                image = QImage(skin.size(), QImage.Format.Format_ARGB32)
                image.fill(0)
                skin.render(image)
                skin.close()


if __name__ == "__main__":
    unittest.main()
