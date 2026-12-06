"""Armar/desarmar o Alarme: o horário voa entre os números grandes e o lugar do nome ("Voo do horário")."""

import json
import os
import sys
import unittest
from unittest import mock

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.widgets.timer.mode_motion import ArmFlight
from app.widgets.timer.skins import base_skin

H, M = 3600, 60
ALARM = 7 * H + 30 * M


class ArmFlightRuleTests(unittest.TestCase):
    def _arm(self, now=0.0):
        flight = ArmFlight()
        flight.start(1, "ALARME", "07:30", ALARM, None, now)
        return flight

    def test_arming_flies_from_the_digits_to_the_label_and_settles(self):
        flight = self._arm()
        first = flight.fx(0.0)
        self.assertEqual(first.k, 0.0)                    # começa nos números grandes
        self.assertEqual(first.word_op, 1.0)              # "Alarme" ainda inteiro
        self.assertEqual(first.count_op, 0.0)             # a contagem ainda não entrou
        self.assertEqual((first.src_op, first.dst_op), (1.0, 0.0))
        mid = flight.fx(flight.duration() * 0.2)
        self.assertGreater(mid.k, 0.05)
        self.assertLess(mid.k, 0.95)
        self.assertIsNone(flight.fx(flight.duration()))   # termina limpo: vale o desenho parado

    def test_the_flight_never_jumps(self):
        flight = self._arm()
        step = 1 / 240
        prev = flight.fx(0.0)
        t = step
        while flight.busy(t):
            cur = flight.fx(t)
            self.assertLess(abs(cur.k - prev.k), 0.08, t)     # cada quadro anda pouco (sem pulo)
            self.assertLessEqual(cur.word_op, prev.word_op + 1e-9)   # o nome só some
            self.assertGreaterEqual(cur.count_op, prev.count_op - 1e-9)   # a contagem só aparece
            prev, t = cur, t + step
        self.assertGreater(prev.k, 0.97)
        self.assertGreater(prev.count_op, 0.97)

    def test_disarming_is_the_way_back(self):
        flight = ArmFlight()
        flight.start(-1, "ALARME", "07:30", ALARM, 8045.0, 0.0)
        first = flight.fx(0.0)
        self.assertEqual(first.k, 1.0)                    # sai do lugar do nome
        self.assertEqual(first.count_op, 1.0)
        self.assertEqual(first.word_op, 0.0)
        last = flight.fx(flight.duration() * 0.99)
        self.assertLess(last.k, 0.03)                     # pousa nos números
        self.assertGreater(last.word_op, 0.9)
        self.assertEqual(last.count_seconds, 8045.0)      # a contagem que sai é a que estava na tela

    def test_turning_back_midway_continues_from_where_it_is(self):
        flight = self._arm()
        t = flight.duration() * 0.3
        k_before = flight.fx(t).k
        flight.start(-1, "ALARME", "07:30", ALARM, 8000.0, t)
        self.assertLess(abs(flight.fx(t).k - k_before), 0.02)   # sem voltar do canto de uma vez


class SkinArmFlightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _skins(self):
        from app.widgets.timer.skins.nothing_dot_skin import NothingDotTimerSkin
        from app.widgets.timer.skins.windows_skin import WindowsTimerSkin
        return WindowsTimerSkin, NothingDotTimerSkin

    def _idle(self, skin):
        skin.mode = "alarm"
        skin.alarm_time = ALARM
        skin.set_time_state(float(ALARM), False, "alarm")

    def test_arming_animates_then_settles(self):
        for cls in self._skins():
            with self.subTest(skin=cls.__name__), mock.patch.object(base_skin, "animations_enabled", return_value=True):
                skin = cls()
                self._idle(skin)
                skin.show()
                QTest.qWait(20)
                skin.set_time_state(8045.0, True, "alarm")      # play
                fx = skin.arm_change_fx()
                self.assertIsNotNone(fx)                          # anima: não pula para o lugar
                self.assertEqual(fx.time_text, "07:30")
                self.assertTrue(skin._mode_clock.isActive())
                skin.grab()                                       # pinta no meio do voo sem erro
                QTest.qWait(int(ArmFlight.duration() * 1000) + 120)
                self.assertIsNone(skin.arm_change_fx())           # termina limpo
                self.assertFalse(skin._mode_clock.isActive())
                self.assertEqual(skin.mode_label_text(), "07:30")
                skin.close()

    def test_disarming_flies_back(self):
        cls = self._skins()[0]
        with mock.patch.object(base_skin, "animations_enabled", return_value=True):
            skin = cls()
            self._idle(skin)
            skin.show()
            skin.set_time_state(8045.0, True, "alarm")
            QTest.qWait(int(ArmFlight.duration() * 1000) + 80)
            skin.set_time_state(float(ALARM), False, "alarm")     # pause: o controller volta ao horário
            fx = skin.arm_change_fx()
            self.assertIsNotNone(fx)
            self.assertGreater(fx.k, 0.9)                         # sai do lugar do nome
            self.assertEqual(fx.count_seconds, 8045.0)
            skin.close()

    def test_without_windows_animations_it_switches_at_once(self):
        cls = self._skins()[0]
        with mock.patch.object(base_skin, "animations_enabled", return_value=False):
            skin = cls()
            self._idle(skin)
            skin.show()
            skin.set_time_state(8045.0, True, "alarm")
            self.assertIsNone(skin.arm_change_fx())
            self.assertEqual(skin.mode_change_fx(), (None, None))
            skin.close()

    def test_reset_midflight_cancels_the_flight(self):
        cls = self._skins()[0]
        with mock.patch.object(base_skin, "animations_enabled", return_value=True):
            skin = cls()
            self._idle(skin)
            skin.show()
            skin.set_time_state(8045.0, True, "alarm")
            skin.set_time_state(float(ALARM), False, "alarm")     # pause (voo de volta)
            skin.alarm_time = 0
            skin.set_time_state(0.0, False, "alarm")              # reiniciar zera o horário
            self.assertIsNone(skin.arm_change_fx())               # nada de pousar um horário que não existe mais
            skin.close()

    def test_a_label_change_in_the_same_mode_swaps_instead_of_cutting(self):
        cls = self._skins()[0]
        with mock.patch.object(base_skin, "animations_enabled", return_value=True):
            skin = cls()
            self._idle(skin)
            skin.show()
            skin.set_time_state(8045.0, True, "alarm")
            QTest.qWait(int(ArmFlight.duration() * 1000) + 80)
            skin.alarm_time = 8 * H                                # outro horário com o alarme armado
            skin.set_time_state(9845.0, True, "alarm")
            _digits, label_fx = skin.mode_change_fx()
            self.assertIsNotNone(label_fx)                         # "07:30" -> "08:00" troca, sem corte
            self.assertEqual(label_fx[0], "07:30")
            skin.close()


class ShinraArmFlightPaintTests(unittest.TestCase):
    """A skin de pacote (Shinra) desenha o voo com as próprias peças: o horário sai dos números e vai para o canto."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_the_time_lands_on_the_label(self):
        from app.core.skin_packs import SkinPack
        from app.widgets.timer.skins import art_skin
        from app.widgets.timer.skins.skin import TimerState

        folder = os.path.abspath("assets/skins/shinra")
        if not os.path.isfile(os.path.join(folder, "skin.json")):
            # A arte da Shinra é licenciada e distribuída à parte (fora do repositório, ver .gitignore)
            self.skipTest("arte da skin Shinra não instalada")
        with open(os.path.join(folder, "skin.json"), encoding="utf-8") as fh:
            pack = SkinPack(id="shinra", folder=folder, widget="timer", name="Shinra", subtitle={}, data=json.load(fh))
        look = art_skin.look_for(pack)
        card = QRectF(8, 8, 148, 148)
        label_x = card.left() + look.label_x
        label_cy = card.top() + look.label_cy
        idle = TimerState(mode="alarm", alarm_time=ALARM, current_seconds=ALARM, is_running=False)
        src = art_skin.digits_box(card, 1.0, idle, look)
        dst = art_skin.label_box(label_x, label_cy, "07:30", 1.0, look)
        self.assertGreater(src.height(), dst.height())       # encolhe no voo
        self.assertLess(dst.center().y(), src.center().y())   # e sobe para o canto

        flight = ArmFlight()
        flight.start(1, "ALARME", "07:30", ALARM, None, 0.0)
        for frac in (0.0, 0.1, 0.3, 0.6):
            img = QImage(164, 164, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(QColor(0, 0, 0, 0))
            p = QPainter(img)
            state = TimerState(mode="alarm", alarm_time=ALARM, current_seconds=8045.0, is_running=True,
                               arm_fx=flight.fx(flight.duration() * frac))
            art_skin.paint_art_timer(p, QRectF(0, 0, 164, 164), state, pack=pack)
            p.end()


if __name__ == "__main__":
    unittest.main()
