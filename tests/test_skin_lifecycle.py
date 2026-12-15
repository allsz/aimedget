"""
Testes do módulo compartilhado `app/core/skin_lifecycle.py`:
- Memória de tamanho por skin no Timer e no Music (com fallback retrocompatível)
- Proteção contra saída da tela (`keep_on_screen`) incluindo pontas da arte (`shape_overhang` como Shinra)
- Precedência: Stack ancorada com auto-resize > Modo Automático > Memória por skin
- Ancorado com auto-resize preserva memória individual da skin; ao desancorar, a memória volta
- Ancorado sem auto-resize restaura tamanho da skin e mantém o grupo inteiro na tela
- Multi-monitor (fixa `old_area`), monitor menor (limita sem sobrescrever memória), spam de trocas, oculto e sem animações
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication, QWidget

from app.core import anchor_manager as am
from app.core import skin_lifecycle as sl
from app.core import widget_animator
from app.core.anchor_geometry import Rect
from app.core.config_manager import config_manager
from contextlib import contextmanager
from app.widgets.timer import timer_controller as tc
from app.widgets.timer.skins.base_skin import BaseTimerSkin
from app.widgets.timer.timer_controller import TimerWidgetController

SHINRA_ART = Path(__file__).resolve().parent.parent / "assets" / "skins" / "shinra" / "skin.json"


@contextmanager
def _animations(enabled: bool):
    with mock.patch.object(widget_animator, "animations_enabled", return_value=enabled), \
         mock.patch.object(am, "animations_enabled", return_value=enabled), \
         mock.patch.object(sl, "animations_enabled", return_value=enabled), \
         mock.patch.object(tc, "animations_enabled", return_value=enabled):
        yield


class _DummyNeighbor(QWidget):
    """Widget vizinho mínimo para testar grupos ancorados com o Timer."""

    ANCHOR_KEY = "weather"

    def __init__(self, w: int = 200, h: int = 160):
        super().__init__()
        self._card_w = w
        self._card_h = h
        self._scale = 1.0
        self.resize(w, h)

    def rest_pos(self):
        return self.pos()

    def card_rect(self) -> QRectF:
        return QRectF(0, 0, self.width(), self.height())

    def anchor_card_radius(self) -> float:
        return 12.0

    def set_scale(self, scale: float):
        self._scale = max(0.5, min(2.0, float(scale)))
        self.resize(int(round(self._card_w * self._scale)), int(round(self._card_h * self._scale)))

    def match_card_size(self, target_w=None, target_h=None, animate: bool = False):
        if target_w is None and target_h is None:
            return
        base = float(self._card_w if target_w is not None else self._card_h)
        target = float(target_w if target_w is not None else target_h)
        if base > 0:
            self.set_scale(target / base)


class SkinLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self._cfg_path = config_manager.config_path
        self._cfg_data = config_manager._data
        config_manager.config_path = os.path.join(tempfile.mkdtemp(), "cfg.json")
        config_manager._data = config_manager._default_config()
        # Reseta AnchorManager isolado por teste
        self._prev_mgr = am._manager
        am._manager = am.AnchorManager()
        self.mgr = am._manager
        self.screen_area = Rect.of(0, 0, 1280, 720)
        self.mgr._screen_areas = lambda: [(self.screen_area, self.screen_area)]

    def tearDown(self):
        if self.mgr is not None:
            self.mgr._clock.stop()
        am._manager = self._prev_mgr
        config_manager.config_path = self._cfg_path
        config_manager._data = self._cfg_data

    def _make_timer(self, skin: str = "windows") -> TimerWidgetController:
        ctrl = TimerWidgetController(skin_name=skin)
        self.addCleanup(lambda: ctrl.skin.close() if ctrl.skin else None)
        return ctrl

    # --- 1. Memória por skin e retrocompatibilidade ---

    def test_timer_remembers_size_per_skin(self):
        with _animations(False):
            ctrl = self._make_timer("windows")
            ctrl.set_scale(220 / 164.0)
            self.assertEqual(ctrl.skin.square_side(), 220)

            ctrl.set_skin("shinra")
            ctrl.set_scale(150 / 164.0)
            self.assertEqual(ctrl.skin.square_side(), 150)

            # Voltando para windows, lembra 220
            ctrl.set_skin("windows")
            self.assertEqual(ctrl.skin.square_side(), 220)

            # Voltando para shinra, lembra 150
            ctrl.set_skin("shinra")
            self.assertEqual(ctrl.skin.square_side(), 150)

    def test_timer_legacy_size_fallback_on_upgrade(self):
        config_manager.save_timer_size(210, 210)  # grava só `size` legado, sem `skin_sizes`
        config_manager.set_timer_active_skin("windows")
        self.assertEqual(config_manager.get_timer_saved_size(skin_id="windows"), (210, 210))

    # --- 2. Proteção de borda + pontas da arte (Shinra) ---

    def test_visual_overhang_includes_art_skin_tips(self):
        if not SHINRA_ART.is_file():
            # A arte da Shinra é licenciada e distribuída à parte (fora do repositório, ver .gitignore); sem ela o
            # timer cai na skin padrão, que não tem pontas
            self.skipTest("arte da skin Shinra não instalada")
        ctrl = self._make_timer("shinra")
        ov = am.visual_overhang(ctrl.skin)
        self.assertTrue(any(v > 4.0 for v in ov), f"Shinra deveria expor overhang das pontas, veio {ov}")

    def test_switching_to_shinra_near_edge_keeps_tips_inside_screen(self):
        with _animations(False):
            ctrl = self._make_timer("windows")
            ctrl.set_scale(164 / 164.0)
            # Encosta a skin Padrão bem na borda direita e superior da tela (0..1280 x 0..720)
            ctrl.skin.move_square_to(1280 - 164, 0)
            ctrl.skin.show()
            QApplication.processEvents()

            # Troca para Shinra (que tem pontas de losango passando ~14px além do cartão)
            ctrl.set_skin("shinra")
            QApplication.processEvents()

            vis = am.visual_rect(ctrl.skin)
            self.assertGreaterEqual(vis.l, self.screen_area.l - 0.5)
            self.assertGreaterEqual(vis.t, self.screen_area.t - 0.5)
            self.assertLessEqual(vis.r, self.screen_area.r + 0.5)
            self.assertLessEqual(vis.b, self.screen_area.b + 0.5)

    def test_switching_near_shared_edge_stays_on_original_monitor(self):
        left_mon = Rect.of(0, 0, 1000, 720)
        right_mon = Rect.of(1000, 0, 1000, 720)
        self.mgr._screen_areas = lambda: [(left_mon, left_mon), (right_mon, right_mon)]

        with _animations(False):
            config_manager.save_timer_size(140, 140, skin_id="windows")
            config_manager.save_timer_size(240, 240, skin_id="shinra")
            ctrl = self._make_timer("windows")
            # Coloca o Windows encostado na borda direita do monitor esquerdo
            ctrl.skin.move_square_to(860, 100)
            ctrl.skin.show()
            QApplication.processEvents()

            ctrl.set_skin("shinra")
            QApplication.processEvents()

            vis = am.visual_rect(ctrl.skin)
            # Deve continuar inteiro no monitor esquerdo, nunca pular para o direito
            self.assertLessEqual(vis.r, left_mon.r + 0.5)
            self.assertGreaterEqual(vis.l, left_mon.l - 0.5)

    def test_small_monitor_clamps_visually_without_overwriting_saved_size(self):
        tiny = Rect.of(0, 0, 190, 190)
        self.mgr._screen_areas = lambda: [(tiny, tiny)]

        with _animations(False):
            config_manager.save_timer_size(240, 240, skin_id="shinra")
            ctrl = self._make_timer("windows")
            ctrl.skin.move_square_to(10, 10)
            ctrl.skin.show()
            QApplication.processEvents()

            ctrl.set_skin("shinra")
            QApplication.processEvents()

            self.assertLess(ctrl.skin.square_side(), 240)
            # A memória salva de shinra continua intacta
            self.assertEqual(config_manager.get_timer_saved_size(skin_id="shinra"), (240, 240))

    # --- 3. Ancorado COM e SEM auto-resize ---

    def test_anchored_stack_with_auto_resize_keeps_stack_size_and_preserves_skin_memory(self):
        with _animations(False):
            config_manager.save_timer_size(150, 150, skin_id="windows")
            config_manager.save_timer_size(240, 240, skin_id="shinra")

            neighbor = _DummyNeighbor(w=190, h=140)
            self.addCleanup(neighbor.close)
            neighbor.move(300, 100)
            neighbor.show()
            self.mgr.register(neighbor)

            ctrl = self._make_timer("windows")
            ctrl.skin.move_square_to(300, 260)
            ctrl.skin.show()
            QApplication.processEvents()

            # Empilha com auto-resize (match_size=True): Timer adota largura de cartão 190 (lado 190+16=206)
            self.mgr.align_widgets(neighbor, axis="y", align=0, match_size=True, save=False)
            self.assertEqual(ctrl.skin.square_side(), 206)

            # Troca para Shinra: mantém tamanho da stack (206), NÃO pula para 240 e NÃO sobrescreve 240!
            ctrl.set_skin("shinra")
            QApplication.processEvents()
            self.assertEqual(ctrl.skin.square_side(), 206)
            self.assertEqual(config_manager.get_timer_saved_size(skin_id="shinra"), (240, 240))

            # Ao desancorar e trocar novamente, a memória individual volta a valer
            self.mgr.detach(ctrl.skin)
            ctrl.set_skin("windows")
            self.assertEqual(ctrl.skin.square_side(), 150)
            ctrl.set_skin("shinra")
            self.assertEqual(ctrl.skin.square_side(), 240)

    def test_anchored_stack_without_auto_resize_restores_skin_size_and_keeps_group_on_screen(self):
        with _animations(False):
            config_manager.save_timer_size(140, 140, skin_id="windows")
            config_manager.save_timer_size(240, 240, skin_id="shinra")

            neighbor = _DummyNeighbor(w=180, h=160)
            self.addCleanup(neighbor.close)
            neighbor.move(1080, 100)
            neighbor.show()
            self.mgr.register(neighbor)

            ctrl = self._make_timer("windows")
            ctrl.skin.move_square_to(1080, 280)
            ctrl.skin.show()
            QApplication.processEvents()

            # Empilha SEM auto-resize perto da borda direita
            self.mgr.align_widgets(neighbor, axis="y", align=0, match_size=False, save=False)

            # Troca para Shinra (240px): restaura 240px e empurra o grupo todo para caber no monitor
            ctrl.set_skin("shinra")
            QApplication.processEvents()

            self.assertEqual(ctrl.skin.square_side(), 240)
            for w in (neighbor, ctrl.skin):
                vis = am.visual_rect(w)
                self.assertGreaterEqual(vis.l, self.screen_area.l - 0.5)
                self.assertLessEqual(vis.r, self.screen_area.r + 0.5)
                self.assertGreaterEqual(vis.t, self.screen_area.t - 0.5)
                self.assertLessEqual(vis.b, self.screen_area.b + 0.5)

    # --- 4. Trocas rápidas (spam) e troca oculta ---

    def test_rapid_consecutive_switches_do_not_drift_or_corrupt_size(self):
        with _animations(True):
            config_manager.save_timer_size(164, 164, skin_id="windows")
            config_manager.save_timer_size(210, 210, skin_id="shinra")
            ctrl = self._make_timer("windows")
            ctrl.skin.move_square_to(300, 200)
            ctrl.skin.show()
            QApplication.processEvents()

            # Spam rápido de trocas antes dos overlays terminarem
            ctrl.set_skin("shinra")
            ctrl.set_skin("windows")
            ctrl.set_skin("shinra")
            overlay = getattr(ctrl.skin, "_skin_switch_overlay", None)
            if overlay is not None:
                overlay.finish()
            QApplication.processEvents()

            # Posição não derivou para fora e skin final é shinra
            self.assertEqual(ctrl.active_skin_name, "shinra")
            self.assertEqual(ctrl.skin.square_origin().x(), 300)
            self.assertEqual(ctrl.skin.square_origin().y(), 200)

    def test_timer_skin_switch_resizes_directly_in_one_step_without_second_phase(self):
        with _animations(True):
            config_manager.save_timer_size(150, 150, skin_id="windows")
            config_manager.save_timer_size(230, 230, skin_id="shinra")
            ctrl = self._make_timer("windows")
            ctrl.skin.move_square_to(300, 200)
            ctrl.skin.show()
            QApplication.processEvents()

            ctrl.set_skin("shinra")
            overlay = getattr(ctrl.skin, "_skin_switch_overlay", None)
            self.assertIsNotNone(overlay)
            # O overlay já recebe old.size = 150-16 (134) e new.size = 230-16 (214) direto, em um único movimento
            self.assertAlmostEqual(overlay.old.size[0], 134.0, delta=1.5)
            self.assertAlmostEqual(overlay.new.size[0], 214.0, delta=1.5)
            overlay.finish()
            QApplication.processEvents()

            self.assertEqual(ctrl.skin.square_side(), 230)
            self.assertFalse(ctrl._side_anim.is_active())

    def test_hidden_skin_switch_applies_size_and_fits_on_show(self):
        with _animations(False):
            config_manager.set_timer_position_remembered(True)
            config_manager.save_timer_position(1280 - 164, 0)
            config_manager.save_timer_size(164, 164, skin_id="windows")
            config_manager.save_timer_size(220, 220, skin_id="shinra")

            ctrl = self._make_timer("windows")
            # Troca via Hub com o widget oculto
            self.assertFalse(ctrl.skin.isVisible())
            ctrl.set_skin("shinra")
            self.assertEqual(ctrl.skin.square_side(), 220)

            # Ao exibir, keep_on_screen ajusta para caber inteiro na tela (incluindo pontas)
            ctrl.show()
            QApplication.processEvents()
            vis = am.visual_rect(ctrl.skin)
            self.assertGreaterEqual(vis.l, self.screen_area.l - 0.5)
            self.assertLessEqual(vis.r, self.screen_area.r + 0.5)
            self.assertGreaterEqual(vis.t, self.screen_area.t - 0.5)

    def test_timer_as_stack_reference_with_auto_resize_keeps_stack_width_on_skin_switch(self):
        with _animations(False):
            config_manager.save_timer_size(180, 180, skin_id="windows")
            config_manager.save_timer_size(240, 240, skin_id="shinra")

            neighbor = _DummyNeighbor(w=210, h=140)
            self.addCleanup(neighbor.close)
            neighbor.move(300, 300)
            neighbor.show()
            self.mgr.register(neighbor)

            ctrl = self._make_timer("windows")
            ctrl.skin.move_square_to(300, 100)
            ctrl.skin.show()
            QApplication.processEvents()

            # Timer é o widget clicado (referência) ao igualar o tamanho da pilha
            self.mgr.align_widgets(ctrl.skin, axis="y", align=0, match_size=True, save=False)
            self.assertEqual(ctrl.skin.square_side(), 180)

            # Trocar para Shinra mantém a largura da stack (180) sem sobrescrever 240
            ctrl.set_skin("shinra")
            QApplication.processEvents()
            self.assertEqual(ctrl.skin.square_side(), 180)
            self.assertEqual(config_manager.get_timer_saved_size(skin_id="shinra"), (240, 240))

    def test_music_controller_uses_shared_lifecycle_and_stays_on_screen(self):
        from app.widgets.music.music_controller import MusicWidgetController
        from app.widgets.music import music_controller as mc

        class _FakeWorker:
            media_updated = mock.MagicMock()
            repeat_state_changed = mock.MagicMock()
            transport_caps_changed = mock.MagicMock()
            last_transport_caps = (True, True)
            _last_repeat_ui = -1
            def send_command(self, *args, **kwargs):
                pass

        with _animations(False), mock.patch.object(mc, "animations_enabled", return_value=False):
            ctrl = MusicWidgetController(skin_name="vinyl", media_worker=_FakeWorker())
            self.addCleanup(lambda: ctrl.skin.close() if ctrl.skin else None)
            ctrl.skin.move_card_to(1280 - 100, 100)  # empurra para fora da borda direita
            ctrl.skin.show()
            QApplication.processEvents()

            ctrl.set_skin("fullcover")
            QApplication.processEvents()
            vis = am.visual_rect(ctrl.skin)
            self.assertLessEqual(vis.r, self.screen_area.r + 0.5)
            self.assertGreaterEqual(vis.l, self.screen_area.l - 0.5)

    def test_polymorphic_contract_on_all_widget_window_bases(self):
        from app.ui_components.floating_card import FloatingCard
        from app.widgets.music.skins.base_skin import BaseMusicSkin
        for cls in (FloatingCard, BaseMusicSkin, BaseTimerSkin):
            for method in ("card_rect", "card_origin", "move_card_to", "match_card_size", "is_occluded", "set_occluded"):
                self.assertTrue(callable(getattr(cls, method, None)), f"{cls.__name__} precisa implementar {method}()")
        for cls in (BaseMusicSkin, BaseTimerSkin):
            self.assertTrue(callable(getattr(cls, "set_group_side", None)), f"{cls.__name__} precisa implementar set_group_side()")


if __name__ == "__main__":
    unittest.main()
