"""Rolagem suave do Hub (estilo Lenis): a roda move um alvo e a posição caminha até ele, sem pular."""

import sys
import time
import unittest
from unittest import mock

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QWidget

from app.hub.base_page import HubScrollArea
from app.hub.components import smooth_scroll


def _wheel(area, notches: int, pixel: bool = False, modifiers=Qt.KeyboardModifier.NoModifier):
    pos = QPointF(50, 50)
    angle = QPoint(0, 120 * notches)
    pixel_delta = QPoint(0, 40 * notches) if pixel else QPoint(0, 0)
    ev = QWheelEvent(pos, area.viewport().mapToGlobal(pos), pixel_delta, angle,
                     Qt.MouseButton.NoButton, modifiers, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(area.viewport(), ev)
    return ev


def _pump(ms: int, until=None):
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        QApplication.processEvents()
        if until is not None and until():
            return
        time.sleep(0.004)


class SmoothScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.area = HubScrollArea()
        self.area.setWidgetResizable(True)
        content = QWidget()
        content.setMinimumHeight(3000)
        self.area.setWidget(content)
        self.area.resize(360, 400)
        self.area.show()
        QApplication.processEvents()
        self.bar = self.area.verticalScrollBar()
        self.scroller = self.area._smooth

    def tearDown(self):
        self.area.close()

    def test_wheel_animates_instead_of_jumping(self):
        ev = _wheel(self.area, -1)           # um clique para baixo
        self.assertTrue(ev.isAccepted())
        self.assertEqual(self.bar.value(), 0)             # nada pulou no mesmo instante
        self.assertTrue(self.scroller.is_animating())
        values = []
        self.bar.valueChanged.connect(values.append)
        _pump(1500, until=lambda: not self.scroller.is_animating())
        self.assertGreater(len(values), 5)                # passou por vários valores intermediários
        self.assertEqual(values, sorted(values))          # só cresce: sem tremida nem volta
        self.assertEqual(self.bar.value(), int(smooth_scroll.WHEEL_STEP_PX))

    def test_every_frame_moves_until_it_settles(self):
        """A barra só tem posições inteiras: a cauda não pode andar frações de pixel (1 px, parado, 1 px... = 30 Hz)."""
        for hz in (60, 144, 240):
            self.bar.setValue(0)
            clock = [100.0]
            with mock.patch.object(smooth_scroll.time, "perf_counter", lambda: clock[0]):
                _wheel(self.area, -1)
                self.scroller._timer.stop()           # o teste anda os quadros
                values, frames = [self.bar.value()], 0
                while self.scroller.target() != self.bar.value() and frames < 400:
                    clock[0] += 1.0 / hz
                    self.scroller._step()
                    values.append(self.bar.value())
                    frames += 1
            steps = [b - a for a, b in zip(values, values[1:])]
            stalls = sum(1 for s in steps if s == 0)
            self.assertEqual(self.bar.value(), int(smooth_scroll.WHEEL_STEP_PX), hz)
            self.assertLessEqual(stalls, 1, (hz, steps))                  # no máximo o arredondamento do último px
            self.assertLess(frames / hz, 0.5, hz)                          # assenta em menos de meio segundo

    def test_ends_clean(self):
        _wheel(self.area, -2)
        _pump(2000, until=lambda: not self.scroller.is_animating())
        self.assertFalse(self.scroller.is_animating())
        self.assertEqual(self.bar.value(), int(2 * smooth_scroll.WHEEL_STEP_PX))
        self.assertEqual(self.scroller.target(), 2 * smooth_scroll.WHEEL_STEP_PX)

    def test_clicks_in_a_row_accumulate_into_one_target(self):
        for _ in range(3):
            _wheel(self.area, -1)
        self.assertEqual(self.scroller.target(), 3 * smooth_scroll.WHEEL_STEP_PX)

    def test_target_is_clamped_to_the_range(self):
        _wheel(self.area, 5)                 # para cima já no topo
        self.assertEqual(self.scroller.target(), 0)
        _wheel(self.area, -1000)
        self.assertEqual(self.scroller.target(), self.bar.maximum())

    def test_touchpad_and_ctrl_pass_through(self):
        ev = _wheel(self.area, -1, pixel=True)
        self.assertFalse(self.scroller.is_animating())
        self.assertGreater(self.bar.value(), 0)           # o Qt rolou do jeito dele, na hora
        self.bar.setValue(0)
        _wheel(self.area, -1, modifiers=Qt.KeyboardModifier.ControlModifier)
        self.assertFalse(self.scroller.is_animating())

    def test_external_change_cancels_the_animation(self):
        _wheel(self.area, -5)
        _pump(60)
        self.assertTrue(self.scroller.is_animating())
        self.bar.setValue(1000)              # barra arrastada / setValue de fora
        self.assertFalse(self.scroller.is_animating())
        _pump(120)
        self.assertEqual(self.bar.value(), 1000)
        _wheel(self.area, -1)                # a próxima roda parte de onde o usuário parou
        self.assertEqual(self.scroller.target(), 1000 + smooth_scroll.WHEEL_STEP_PX)

    def test_without_animations_the_qt_default_runs(self):
        with mock.patch.object(smooth_scroll, "animations_enabled", return_value=False):
            ev = _wheel(self.area, -1)
        self.assertFalse(self.scroller.is_animating())
        self.assertGreater(self.bar.value(), 0)           # na hora
        self.assertTrue(ev.isAccepted())


if __name__ == "__main__":
    unittest.main()
