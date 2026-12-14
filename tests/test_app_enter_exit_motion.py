"""Abrir e encerrar o app ("Sweep da bandeja", estilo 01 de mockups/app-start-quit-motion.html): ao abrir, os widgets
esperam invisíveis do lado da barra de tarefas e entram juntos quando o app já desenha; ao encerrar, voltam para a
barra antes de o app sair. Mais a troca de área perdida ao criar uma área de trabalho."""

import sys
import time
import unittest
import uuid
from unittest import mock

from PySide6.QtCore import QCoreApplication, QPoint, QRect, Qt
from PySide6.QtWidgets import QApplication, QWidget

from app.core import quit_motion, taskbar_edge
from app.core import widget_animator as wa
from app.core.startup_reveal import StartupReveal
from app.core.virtual_desktop_watcher import next_state, switch_direction

_app = QApplication.instance() or QApplication(sys.argv)

A, B, C = (uuid.uuid4().bytes for _ in range(3))


def _pump(sec: float):
    end = time.perf_counter() + sec
    while time.perf_counter() < end:
        QCoreApplication.processEvents()
        time.sleep(0.004)


class _Card(wa.AnimatedSkinMixin, QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setGeometry(300, 300, 120, 80)
        self._init_animator()


class _Controller(wa.AnimatedVisibilityMixin):
    def __init__(self, skin):
        self.skin = skin


class _Screen:
    def __init__(self, geo: QRect, avail: QRect):
        self._geo, self._avail = geo, avail

    def geometry(self):
        return self._geo

    def availableGeometry(self):
        return self._avail


class TaskbarSideTests(unittest.TestCase):
    GEO = QRect(0, 0, 1920, 1080)

    def test_side_comes_from_the_work_area(self):
        self.assertEqual(taskbar_edge.screen_side(_Screen(self.GEO, QRect(0, 0, 1920, 1032))), (0, 1))
        self.assertEqual(taskbar_edge.screen_side(_Screen(self.GEO, QRect(0, 48, 1920, 1032))), (0, -1))
        self.assertEqual(taskbar_edge.screen_side(_Screen(self.GEO, QRect(48, 0, 1872, 1080))), (-1, 0))
        self.assertEqual(taskbar_edge.screen_side(_Screen(self.GEO, QRect(0, 0, 1872, 1080))), (1, 0))

    def test_second_monitor_uses_its_own_offset(self):
        geo = QRect(1920, -200, 2560, 1440)
        self.assertEqual(taskbar_edge.screen_side(_Screen(geo, QRect(1920, -152, 2560, 1392))), (0, -1))

    def test_auto_hidden_taskbar_asks_windows_then_falls_back_to_bottom(self):
        full = _Screen(self.GEO, QRect(self.GEO))
        with mock.patch.object(taskbar_edge, "_appbar_side", return_value=(0, -1)):
            self.assertEqual(taskbar_edge.screen_side(full), (0, -1))
        with mock.patch.object(taskbar_edge, "_appbar_side", return_value=None):
            self.assertEqual(taskbar_edge.screen_side(full), (0, 1))


class _CardCase(unittest.TestCase):
    def setUp(self):
        self.card = _Card()
        self.rest = QPoint(300, 300)
        self._anim = mock.patch.object(wa, "animations_enabled", return_value=True)
        self._anim.start()

    def tearDown(self):
        self._anim.stop()
        self.card.animator.settle()
        self.card.close()
        self.card.deleteLater()
        QCoreApplication.processEvents()

    def _record(self, until, max_sec=2.0):
        samples = []
        end = time.perf_counter() + max_sec
        while time.perf_counter() < end and not until():
            QCoreApplication.processEvents()
            if until():
                break   # a última batida já terminou a animação: o quadro final é checado à parte
            samples.append((self.card.pos() - self.rest, self.card.windowOpacity(), self.card.rest_pos()))
            time.sleep(0.004)
        return samples


class StartupEnterTests(_CardCase):
    def test_waits_invisible_on_the_taskbar_side_until_released(self):
        self.assertTrue(self.card.animator.enter_held(0, 1))
        self.assertTrue(self.card.isVisible())
        self.assertTrue(self.card.animator.is_held())
        _pump(0.15)   # o tempo passa, mas a entrada não gasta nada nem anda enquanto espera
        self.assertEqual(self.card.windowOpacity(), 0.0)
        self.assertEqual(self.card.pos() - self.rest, QPoint(0, wa.SWEEP_PX))
        self.assertEqual(self.card.rest_pos(), self.rest)
        self.assertTrue(self.card.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))

    def test_enters_from_the_taskbar_after_release_and_ends_clean(self):
        self.card.animator.enter_held(0, 1)
        self.card.animator.release_hold()
        self.assertFalse(self.card.animator.is_held())
        samples = self._record(lambda: not self.card.animator.is_sweeping())
        ys = [off.y() for off, _o, _r in samples]
        self.assertGreater(len(set(ys)), 6)                                # anima, não pula
        self.assertTrue(all(off.x() == 0 for off, _o, _r in samples))      # só no eixo da barra
        self.assertTrue(all(0 <= y <= wa.SWEEP_PX for y in ys))            # vem de baixo, sem passar do lugar
        self.assertTrue(all(b <= a for a, b in zip(ys, ys[1:])))
        ops = [o for _off, o, _r in samples]
        self.assertTrue(all(b >= a - 1e-6 for a, b in zip(ops, ops[1:])))
        self.assertTrue(all(r == self.rest for *_x, r in samples))         # o repouso nunca muda
        self.assertEqual(self.card.pos(), self.rest)
        self.assertEqual(self.card.windowOpacity(), 1.0)
        self.assertFalse(self.card.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))

    def test_side_taskbar_enters_sideways(self):
        self.card.animator.enter_held(-1, 0)
        self.assertEqual(self.card.pos() - self.rest, QPoint(-wa.SWEEP_PX, 0))
        self.card.animator.release_hold()
        self._record(lambda: not self.card.animator.is_sweeping())
        self.assertEqual(self.card.pos(), self.rest)

    def test_show_while_waiting_does_not_skip_the_entrance(self):
        self.card.animator.enter_held(0, 1)
        self.card.animator.show(wa.AnimatedVisibilityMixin.APPEAR_MS)
        self.assertTrue(self.card.animator.is_held())
        self.card.animator.release_hold()
        _pump(0.03)
        self.card.animator.show(wa.AnimatedVisibilityMixin.APPEAR_MS)   # já entrando: continua de onde está
        self.assertTrue(self.card.animator.is_sweeping())

    def test_without_windows_animations_appears_in_place(self):
        with mock.patch.object(wa, "animations_enabled", return_value=False):
            self.assertFalse(self.card.animator.enter_held(0, 1))
        self.assertTrue(self.card.isVisible())
        self.assertFalse(self.card.animator.is_animating())
        self.assertEqual(self.card.pos(), self.rest)
        self.assertEqual(self.card.windowOpacity(), 1.0)


class StartupRevealTests(_CardCase):
    def setUp(self):
        super().setUp()
        self.reveal = StartupReveal()
        self._patch = mock.patch("app.core.startup_reveal._reveal", self.reveal)
        self._patch.start()
        self._side = mock.patch("app.core.taskbar_edge.widget_side", return_value=(0, 1))
        self._side.start()

    def tearDown(self):
        self.reveal.release()
        self._side.stop()
        self._patch.stop()
        super().tearDown()

    def test_widgets_opened_during_startup_wait_and_enter_together(self):
        self.reveal.begin()
        ctl = _Controller(self.card)
        ctl._animate_show()
        self.assertTrue(self.card.animator.is_held())
        other = _Card()
        other.move(500, 300)
        try:
            _Controller(other)._animate_show()
            self.assertTrue(other.animator.is_held())
            self.reveal.release()
            self.assertFalse(self.card.animator.is_held())
            self.assertFalse(other.animator.is_held())
            self.assertTrue(self.card.animator.is_sweeping() and other.animator.is_sweeping())
            self._record(lambda: not self.card.animator.is_sweeping())
            self.assertEqual(self.card.pos(), self.rest)
            self.assertEqual(self.card.windowOpacity(), 1.0)
        finally:
            other.animator.settle()
            other.close()
            other.deleteLater()

    def test_release_comes_once_the_event_loop_draws_smoothly(self):
        self.reveal.begin()
        _Controller(self.card)._animate_show()
        self.reveal.release_when_settled()
        self.assertTrue(self.card.animator.is_held())   # nada antes de o laço girar
        end = time.perf_counter() + 2.0
        while time.perf_counter() < end and self.reveal.is_pending():
            QCoreApplication.processEvents()
            time.sleep(0.004)
        self.assertFalse(self.reveal.is_pending())
        self.assertFalse(self.card.animator.is_held())

    def test_after_startup_the_usual_appear_is_used(self):
        ctl = _Controller(self.card)
        ctl._animate_show()   # nada pendente: o surgir de sempre
        self.assertFalse(self.card.animator.is_held())
        self.assertFalse(self.card.animator.is_sweeping())
        self.assertTrue(self.card.isVisible())


class ExitTests(_CardCase):
    def setUp(self):
        super().setUp()
        self.card.show()
        _pump(0.03)

    def test_goes_back_to_the_taskbar_and_fades_without_touching_the_rest_position(self):
        self.card.animator.exit_to(0, 1)
        self.assertTrue(self.card.animator.is_exiting())
        self.assertTrue(self.card.animator.is_hiding())
        samples = self._record(lambda: not self.card.animator.is_exiting())
        ys = [off.y() for off, _o, _r in samples]
        self.assertGreater(len(set(ys)), 6)
        self.assertTrue(all(0 <= y <= wa.SWEEP_PX for y in ys))
        self.assertTrue(all(b >= a for a, b in zip(ys, ys[1:])))           # só para a barra
        ops = [o for _off, o, _r in samples]
        self.assertTrue(all(b <= a + 1e-6 for a, b in zip(ops, ops[1:])))  # só se apaga
        self.assertTrue(all(r == self.rest for *_x, r in samples))
        # termina invisível, de volta ao repouso (quem ler pos() ao sair não grava o desvio), ainda "aberto"
        self.assertEqual(self.card.windowOpacity(), 0.0)
        self.assertEqual(self.card.pos(), self.rest)
        self.assertTrue(self.card.isVisible())

    def test_exit_during_the_entrance_starts_where_it_is(self):
        self.card.hide()
        self.card.animator.enter_held(0, 1)
        self.card.animator.release_hold()
        _pump(0.06)
        before = (self.card.pos() - self.rest).y()
        self.card.animator.exit_to(0, 1)
        self.assertLessEqual(abs((self.card.pos() - self.rest).y() - before), 1)
        self._record(lambda: not self.card.animator.is_exiting())
        self.assertEqual(self.card.windowOpacity(), 0.0)

    def test_settle_ends_the_exit_invisible(self):
        self.card.animator.exit_to(1, 0)
        _pump(0.05)
        self.card.animator.settle()
        self.assertFalse(self.card.animator.is_exiting())
        self.assertEqual(self.card.windowOpacity(), 0.0)
        self.assertEqual(self.card.pos(), self.rest)


class LeaveThenTests(_CardCase):
    def setUp(self):
        super().setUp()
        self.card.show()
        _pump(0.03)
        quit_motion._pending = None
        self._side = mock.patch.object(quit_motion, "widget_side", return_value=(0, 1))
        self._side.start()
        # Só o cartão do teste: na suíte inteira, janelas que outros testes deixaram na tela também "saíam"
        self._tops = mock.patch.object(quit_motion.QApplication, "topLevelWidgets", return_value=[self.card])
        self._tops.start()

    def tearDown(self):
        self._tops.stop()
        self._side.stop()
        quit_motion._pending = None
        super().tearDown()

    def test_quits_only_after_the_widgets_left(self):
        calls = []
        quit_motion.leave_then(lambda: calls.append(time.perf_counter()))
        t0 = time.perf_counter()
        self.assertEqual(calls, [])
        self.assertTrue(self.card.animator.is_exiting())
        _pump((wa.EXIT_MS + quit_motion.EXIT_SLACK_MS) / 1000.0 + 0.2)
        self.assertEqual(len(calls), 1)
        self.assertGreaterEqual((calls[0] - t0) * 1000.0, wa.EXIT_MS)
        self.assertEqual(self.card.windowOpacity(), 0.0)

    def test_asking_again_quits_at_once_and_only_once(self):
        calls = []
        quit_motion.leave_then(lambda: calls.append("tray"))
        quit_motion.leave_then(lambda: calls.append("again"))
        self.assertEqual(calls, ["tray"])
        _pump((wa.EXIT_MS + quit_motion.EXIT_SLACK_MS) / 1000.0 + 0.1)
        self.assertEqual(calls, ["tray"])

    def test_without_windows_animations_quits_at_once(self):
        calls = []
        with mock.patch.object(wa, "animations_enabled", return_value=False):
            quit_motion.leave_then(lambda: calls.append(1))
        self.assertEqual(calls, [1])
        self.assertFalse(self.card.animator.is_exiting())
        self.assertEqual(self.card.windowOpacity(), 1.0)

    def test_nothing_on_screen_quits_at_once(self):
        self.card.hide()
        calls = []
        quit_motion.leave_then(lambda: calls.append(1))
        self.assertEqual(calls, [1])


class NewDesktopSwitchTests(unittest.TestCase):
    def test_half_written_creation_is_not_lost(self):
        """Ctrl+Win+D gravando a área atual antes da lista: a troca ainda é vista quando a lista chega."""
        state = (A, [A, B])
        half = (C, [A, B])            # a área nova já é a atual, mas ainda não está na lista
        full = (C, [A, B, C])
        self.assertEqual(switch_direction(state, half), 0)
        state = next_state(state, half)
        self.assertEqual(state, (A, [A, B]))   # a leitura pela metade não vira referência
        self.assertEqual(switch_direction(state, full), 1)
        self.assertEqual(next_state(state, full), full)

    def test_list_first_then_current(self):
        state = (A, [A, B])
        listed = (A, [A, B, C])
        self.assertEqual(switch_direction(state, listed), 0)
        state = next_state(state, listed)
        self.assertEqual(switch_direction(state, (C, [A, B, C])), 1)

    def test_unreadable_keeps_the_last_state(self):
        self.assertEqual(next_state((A, [A]), None), (A, [A]))


if __name__ == "__main__":
    unittest.main()
