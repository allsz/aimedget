"""
Regressão cross-widget para cursor de redimensionamento e hover (ResizeCursorMixin):
Garante em TODAS as famílias de janela (Timer: Windows, NothingDot, FocusRing, ArtTimerSkin/Shinra;
Music: BaseMusicSkin; FloatingCard: Weather/Performance/Storage/Battery):
- Entrar de fora para dentro diretamente na alça mostra `SizeFDiagCursor` na hora (`enterEvent`)
- Sair da janela direto pela alça (`leaveEvent`) e reentrar de fora para dentro direto na alça volta
  para `SizeFDiagCursor` todas as vezes (regressão exata de `tests/bugs/resizeBugOnTimer.mp4`)
- Mover da alça para área vazia volta para `ArrowCursor` (cursor não fica preso)
- `WM_SETCURSOR (HTCLIENT)` sincroniza o cursor nativo do Windows em todas as bases via `ResizeCursorMixin`
"""

import ctypes
import sys
import unittest
from ctypes import wintypes
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

from app.core import desktop_layer, skin_packs
from app.ui_components import resize_grip as rg
from app.ui_components.floating_card import FloatingCard
from app.widgets.music.skins.base_skin import BaseMusicSkin
from app.widgets.timer.skins import art_skin
from app.widgets.timer.skins.base_skin import BaseTimerSkin
from app.widgets.timer.skins.focus_ring_skin import FocusRingTimerSkin
from app.widgets.timer.skins.nothing_dot_skin import NothingDotTimerSkin
from app.widgets.timer.skins.windows_skin import WindowsTimerSkin

_app = QApplication.instance() or QApplication([])


def _move_mouse(widget, pos: QPointF):
    ev = QMouseEvent(
        QEvent.Type.MouseMove,
        pos,
        pos,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    widget.mouseMoveEvent(ev)


def _enter_mouse(widget, pos: QPointF):
    ev = QEnterEvent(pos, pos, pos)
    widget.enterEvent(ev)


def _leave_mouse(widget):
    widget.leaveEvent(QEvent(QEvent.Type.Leave))


class _TestFloatingCard(FloatingCard):
    ANCHOR_KEY = "weather"

    def __init__(self):
        super().__init__(220, 140)

    def paint_card_content(self, p, rect, now):
        pass


class WidgetResizeCursorTests(unittest.TestCase):
    def _timer_skins(self):
        skins = [
            ("WindowsTimerSkin", WindowsTimerSkin()),
            ("NothingDotTimerSkin", NothingDotTimerSkin()),
            ("FocusRingTimerSkin", FocusRingTimerSkin()),
        ]
        packs = [p for p in skin_packs.discover("timer", ["assets/skins"]) if p.id == "shinra"]
        if packs:
            skins.append(("ArtTimerSkin_shinra", art_skin.make_art_skin_class(packs[0])()))
        return skins

    def test_all_window_bases_inherit_resize_cursor_mixin(self):
        for cls in (FloatingCard, BaseMusicSkin, BaseTimerSkin):
            self.assertTrue(issubclass(cls, rg.ResizeCursorMixin), f"{cls.__name__} deve herdar ResizeCursorMixin")

    def test_timer_leave_from_grip_then_reenter_from_outside_restores_resize_cursor(self):
        """Reproduz exatamente `resizeBugOnTimer.mp4`: sair direto pela alça e voltar de fora direto na alça."""
        for name, skin in self._timer_skins():
            with self.subTest(skin=name):
                self.addCleanup(skin.close)
                grip_pos = QPointF(skin.get_resize_grip_rect().center())
                empty_pos = QPointF(skin.get_card_rect().left() + 4.0, skin.get_card_rect().center().y())

                # 1. Entra por dentro -> vai até a alça
                _move_mouse(skin, empty_pos)
                _move_mouse(skin, grip_pos)
                self.assertEqual(skin.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)
                self.assertTrue(skin._resize_hovered)

                # 2. Sai da janela direto pela alça (sem passar pela área vazia)
                _leave_mouse(skin)
                self.assertEqual(skin.cursor().shape(), Qt.CursorShape.ArrowCursor)
                self.assertFalse(skin._resize_hovered)

                # 3. Reentra de fora diretamente na alça: enterEvent já deve mostrar SizeFDiagCursor!
                _enter_mouse(skin, grip_pos)
                self.assertEqual(skin.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)
                self.assertTrue(skin._resize_hovered)

                # 4. Mesmo sem enterEvent, um mouseMoveEvent direto na alça também precisa mostrar SizeFDiagCursor
                _leave_mouse(skin)
                _move_mouse(skin, grip_pos)
                self.assertEqual(skin.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)
                self.assertTrue(skin._resize_hovered)

                # 5. Sai da alça para área vazia: volta para ArrowCursor
                _move_mouse(skin, empty_pos)
                self.assertEqual(skin.cursor().shape(), Qt.CursorShape.ArrowCursor)
                self.assertFalse(skin._resize_hovered)

    def test_floating_card_enter_and_reenter_directly_on_grip_shows_resize_cursor(self):
        card = _TestFloatingCard()
        self.addCleanup(card.close)
        r = card.card_rect()
        grip_pos = QPointF(r.right() - 4.0, r.bottom() - 4.0)
        empty_pos = QPointF(r.left() + 6.0, r.top() + 6.0)

        _enter_mouse(card, grip_pos)
        self.assertTrue(card._grip_hovered)
        self.assertEqual(card.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)

        _leave_mouse(card)
        self.assertFalse(card._grip_hovered)
        self.assertEqual(card.cursor().shape(), Qt.CursorShape.ArrowCursor)

        _enter_mouse(card, grip_pos)
        self.assertTrue(card._grip_hovered)
        self.assertEqual(card.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)

        _move_mouse(card, empty_pos)
        self.assertFalse(card._grip_hovered)
        self.assertEqual(card.cursor().shape(), Qt.CursorShape.ArrowCursor)

    def test_wm_setcursor_syncs_on_timer_and_floating_card(self):
        card = _TestFloatingCard()
        self.addCleanup(card.close)
        card_grip = QPointF(card.card_rect().right() - 4.0, card.card_rect().bottom() - 4.0)
        card_empty = QPointF(card.card_rect().left() + 6.0, card.card_rect().top() + 6.0)

        timer = NothingDotTimerSkin()
        self.addCleanup(timer.close)
        timer_grip = QPointF(timer.get_resize_grip_rect().center())
        timer_empty = QPointF(timer.get_card_rect().left() + 4.0, timer.get_card_rect().center().y())

        msg = wintypes.MSG()
        msg.message = rg._WM_SETCURSOR
        msg.lParam = rg._HTCLIENT

        for name, widget, grip_pos, empty_pos in (
            ("FloatingCard", card, card_grip, card_empty),
            ("NothingDotTimerSkin", timer, timer_grip, timer_empty),
        ):
            with self.subTest(widget=name):
                applied = []
                with patch.object(desktop_layer, "IS_WINDOWS", True), \
                     patch.object(rg, "_apply_win32_cursor", side_effect=lambda s: (applied.append(s) or True)), \
                     patch.object(widget, "mapFromGlobal", return_value=grip_pos.toPoint()):
                    widget.setCursor(Qt.CursorShape.ArrowCursor)
                    self.assertTrue(widget._handle_wm_setcursor(ctypes.addressof(msg)))
                    self.assertEqual(applied[-1], Qt.CursorShape.SizeFDiagCursor)

                with patch.object(desktop_layer, "IS_WINDOWS", True), \
                     patch.object(rg, "_apply_win32_cursor", side_effect=lambda s: (applied.append(s) or True)), \
                     patch.object(widget, "mapFromGlobal", return_value=empty_pos.toPoint()):
                    widget.setCursor(Qt.CursorShape.SizeFDiagCursor)
                    self.assertTrue(widget._handle_wm_setcursor(ctypes.addressof(msg)))
                    self.assertEqual(applied[-1], Qt.CursorShape.ArrowCursor)

    def test_focus_ring_card_rect_respects_art_margin_and_returns_to_screen_after_resize(self):
        """Regressão exata de `AnelDeFoco_nãovoltou.mp4`: FocusRing respeita `art_margin` e volta para a tela no resize."""
        import os
        import tempfile
        from app.core import anchor_manager as am
        from app.core import skin_lifecycle as sl
        from app.core import widget_animator
        from app.core.anchor_geometry import Rect
        from app.core.config_manager import config_manager
        from app.widgets.timer import timer_controller as tc
        from app.widgets.timer.timer_controller import TimerWidgetController

        prev_path, prev_data = config_manager.config_path, config_manager._data
        prev_mgr = am._manager
        config_manager.config_path = os.path.join(tempfile.mkdtemp(), "cfg.json")
        config_manager._data = config_manager._default_config()
        am._manager = am.AnchorManager()
        area = Rect.of(0, 0, 1280, 720)
        am._manager._screen_areas = lambda: [(area, area)]
        try:
            with patch.object(widget_animator, "animations_enabled", return_value=False), \
                 patch.object(am, "animations_enabled", return_value=False), \
                 patch.object(sl, "animations_enabled", return_value=False), \
                 patch.object(tc, "animations_enabled", return_value=False):
                ctrl = TimerWidgetController(skin_name="focus_ring")
                self.addCleanup(lambda: ctrl.skin.close() if ctrl.skin else None)
                # 1. `card_rect()` do FocusRing deve bater com `square_side() - 2*SHADOW_PAD` (sem inflar por `art_margin`)
                expected_card = ctrl.skin.square_side() - 2.0 * ctrl.skin.SHADOW_PAD
                self.assertAlmostEqual(ctrl.skin.card_rect().width(), expected_card, delta=0.5)
                self.assertAlmostEqual(ctrl.skin.card_rect().height(), expected_card, delta=0.5)

                # 2. Encosta na borda direita e cresce via Hub (`set_scale`): precisa voltar para dentro da tela
                ctrl.skin.move_square_to(1280 - ctrl.skin.square_side(), 100)
                ctrl.skin.show()
                QApplication.processEvents()
                ctrl.set_scale(240 / 164.0)
                QApplication.processEvents()
                vis = am.visual_rect(ctrl.skin)
                self.assertLessEqual(vis.r, area.r + 0.5)

                # 3. Encosta na borda direita de novo e cresce pela alça do canto (`size_committed`): também volta
                ctrl.skin.set_square_side(160)
                ctrl.skin.move_square_to(1280 - 160, 100)
                ctrl.skin.set_square_side(240)
                ctrl.skin.size_committed.emit(240)
                QApplication.processEvents()
                vis2 = am.visual_rect(ctrl.skin)
                self.assertLessEqual(vis2.r, area.r + 0.5)
        finally:
            am._manager._clock.stop()
            am._manager = prev_mgr
            config_manager.config_path, config_manager._data = prev_path, prev_data

    def test_floating_card_returns_to_screen_after_resize(self):
        from app.core import anchor_manager as am
        from app.core import widget_animator
        from app.core.anchor_geometry import Rect
        from app.ui_components import floating_card as fc

        prev_mgr = am._manager
        am._manager = am.AnchorManager()
        area = Rect.of(0, 0, 1280, 720)
        am._manager._screen_areas = lambda: [(area, area)]
        try:
            with patch.object(widget_animator, "animations_enabled", return_value=False), \
                 patch.object(am, "animations_enabled", return_value=False), \
                 patch.object(fc, "animations_enabled", return_value=False):
                card = _TestFloatingCard()
                self.addCleanup(card.close)
                card.move_card_to(1280 - int(card.card_rect().width()), 100)
                card.show()
                am._manager.register(card)
                QApplication.processEvents()

                card.animate_scale_to(1.45)
                QApplication.processEvents()
                vis = am.visual_rect(card)
                self.assertLessEqual(vis.r, area.r + 0.5)
        finally:
            am._manager._clock.stop()
            am._manager = prev_mgr

    def test_live_hub_resize_stays_inside_monitor_and_returns_elastically(self):
        """Arraste ao vivo do slider do Hub nunca empurra para o limbo/outro monitor e volta elasticamente ao diminuir."""
        import os
        import tempfile
        from app.core import anchor_manager as am
        from app.core import skin_lifecycle as sl
        from app.core import widget_animator
        from app.core.anchor_geometry import Rect
        from app.core.config_manager import config_manager
        from app.widgets.timer import timer_controller as tc
        from app.widgets.timer.timer_controller import TimerWidgetController

        prev_path, prev_data = config_manager.config_path, config_manager._data
        prev_mgr = am._manager
        config_manager.config_path = os.path.join(tempfile.mkdtemp(), "cfg.json")
        config_manager._data = config_manager._default_config()
        am._manager = am.AnchorManager()
        mon1 = Rect.of(0, 0, 1000, 720)
        mon2 = Rect.of(1000, 0, 1000, 720)
        am._manager._screen_areas = lambda: [(mon1, mon1), (mon2, mon2)]
        try:
            with patch.object(widget_animator, "animations_enabled", return_value=False), \
                 patch.object(am, "animations_enabled", return_value=False), \
                 patch.object(sl, "animations_enabled", return_value=False), \
                 patch.object(tc, "animations_enabled", return_value=False):
                ctrl = TimerWidgetController(skin_name="shinra")
                self.addCleanup(lambda: ctrl.skin.close() if ctrl.skin else None)
                ctrl.set_scale(150 / 164.0)
                # Posiciona Shinra perto da borda direita e inferior do Monitor 1 (com as pontas dentro de mon1)
                ctrl.skin.move_square_to(820, 540)
                ctrl.skin.show()
                QApplication.processEvents()
                start_origin = ctrl.skin.card_origin()

                # 1. Arrasta o slider para cima (ao vivo, SEM soltar): nunca pode passar de mon1.r nem mon1.b!
                for pct in (1.05, 1.20, 1.35, 1.50):
                    ctrl.apply_scale_live(pct)
                    QApplication.processEvents()
                    vis = am.visual_rect(ctrl.skin)
                    self.assertLessEqual(vis.r, mon1.r + 0.5, f"Vazou para o monitor 2 em {pct*100:.0f}%: {vis}")
                    self.assertLessEqual(vis.b, mon1.b + 0.5, f"Vazou para o limbo inferior em {pct*100:.0f}%: {vis}")
                    self.assertGreaterEqual(vis.l, mon1.l - 0.5)

                # O widget foi empurrado para a esquerda/cima para caber
                self.assertLess(ctrl.skin.card_origin().x(), start_origin.x())

                # 2. Antes de soltar o slider, puxa de volta para o tamanho inicial: retorno elástico!
                ctrl.apply_scale_live(150 / 164.0)
                QApplication.processEvents()
                self.assertAlmostEqual(ctrl.skin.card_origin().x(), start_origin.x(), delta=1.0)
                self.assertAlmostEqual(ctrl.skin.card_origin().y(), start_origin.y(), delta=1.0)

                # 3. Cresce de novo e solta (`set_scale` -> `end_live_resize`): limpa sessão e persiste
                config_manager.set_timer_position_remembered(True)
                ctrl.apply_scale_live(1.45)
                ctrl.set_scale(1.45)
                QApplication.processEvents()
                vis = am.visual_rect(ctrl.skin)
                self.assertLessEqual(vis.r, mon1.r + 0.5)
                self.assertEqual(am._manager._live_resize, {})
        finally:
            am._manager._clock.stop()
            am._manager = prev_mgr
            config_manager.config_path, config_manager._data = prev_path, prev_data

    def test_live_hub_resize_on_anchored_group_pushes_entire_stack_inside_screen(self):
        import os
        import tempfile
        from app.core import anchor_manager as am
        from app.core import skin_lifecycle as sl
        from app.core import widget_animator
        from app.core.anchor_geometry import Rect
        from app.core.config_manager import config_manager
        from app.ui_components import floating_card as fc
        from app.widgets.timer import timer_controller as tc
        from app.widgets.timer.timer_controller import TimerWidgetController

        prev_path, prev_data = config_manager.config_path, config_manager._data
        prev_mgr = am._manager
        config_manager.config_path = os.path.join(tempfile.mkdtemp(), "cfg.json")
        config_manager._data = config_manager._default_config()
        am._manager = am.AnchorManager()
        area = Rect.of(0, 0, 1280, 720)
        am._manager._screen_areas = lambda: [(area, area)]
        try:
            with patch.object(widget_animator, "animations_enabled", return_value=False), \
                 patch.object(am, "animations_enabled", return_value=False), \
                 patch.object(sl, "animations_enabled", return_value=False), \
                 patch.object(fc, "animations_enabled", return_value=False), \
                 patch.object(tc, "animations_enabled", return_value=False):
                card = _TestFloatingCard()
                self.addCleanup(card.close)
                card.move_card_to(1040, 100)
                card.show()
                am._manager.register(card)

                ctrl = TimerWidgetController(skin_name="windows")
                self.addCleanup(lambda: ctrl.skin.close() if ctrl.skin else None)
                ctrl.skin.move_square_to(1040, 260)
                ctrl.skin.show()
                QApplication.processEvents()

                am._manager.align_widgets(card, axis="y", align=0, match_size=False, save=False)

                # Cresce o FloatingCard ao vivo: o grupo inteiro empurra para dentro da tela mantendo o alinhamento
                card.set_scale(1.45)
                QApplication.processEvents()
                for w in (card, ctrl.skin):
                    vis = am.visual_rect(w)
                    self.assertLessEqual(vis.r, area.r + 0.5)
                    self.assertGreaterEqual(vis.l, area.l - 0.5)
        finally:
            am._manager._clock.stop()
            am._manager = prev_mgr
            config_manager.config_path, config_manager._data = prev_path, prev_data


if __name__ == "__main__":
    unittest.main()
