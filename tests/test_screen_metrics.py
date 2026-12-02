"""
Testes automatizados para detecção de resolução, densidade de tela e escala dos widgets.
Pode ser executado com:
  python tests/test_screen_metrics.py
ou:
  pytest tests/test_screen_metrics.py
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

# Garante raiz do projeto no path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QRect, QPointF
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from app.core.config_manager import config_manager
from app.core.screen_metrics import (
    BASELINE_MUSIC_SCALE,
    BASELINE_TIMER_SIZE,
    format_scale_percent,
    get_auto_music_scale,
    get_auto_timer_size,
    get_screen_scale_ratio,
)
from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.ripple_skin import RippleSkin
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin


def sampled_grip_color(skin) -> QColor:
    """A cor que a alça usa de verdade: pinta o widget com a alça à vista (ela registra onde fica) e amostra o fundo."""
    skin._hovered = True
    skin.grab()
    skin._grip_ink.refresh()
    return skin._grip_ink.color()


def make_mock_screen(width: int, height: int):
    screen = MagicMock()
    screen.geometry.return_value = QRect(0, 0, width, height)
    return screen


class TestScreenMetrics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_resolution_scale_ratios(self):
        """Valida se as resoluções comuns do Windows mapeiam para os fatores de escala esperados."""
        cases = [
            (1280, 720, 0.50),    # 720p HD
            (1366, 768, 0.55),    # Notebooks populares
            (1920, 1080, 0.75),   # 1080p Full HD
            (2560, 1440, 1.00),   # 1440p QHD (Baseline canônico do usuário)
            (3440, 1440, 1.00),   # Ultrawide 1440p
            (1080, 1920, 0.75),   # Monitor secundário em modo retrato (portrait)
            (3840, 2160, 1.50),   # 4K UHD
        ]
        for w, h, expected_ratio in cases:
            mock_s = make_mock_screen(w, h)
            ratio = get_screen_scale_ratio(mock_s)
            self.assertAlmostEqual(ratio, expected_ratio, places=2, msg=f"Falha na resolução {w}x{h}")

    def test_music_widget_proportional_scales(self):
        """Valida dimensões resultantes do Music Widget para evitar jumpscares."""
        cases = [
            (1280, 720, 0.25, 240, 135),    # 720p: não invade a tela
            (1920, 1080, 0.375, 360, 202),  # 1080p: proporção idêntica à 1440p
            (2560, 1440, 0.50, 480, 270),   # 1440p: 100% idêntico ao atual
            (3840, 2160, 0.75, 720, 405),   # 4K: nítido e legível
        ]
        for w, h, exp_scale, exp_w, exp_h in cases:
            mock_s = make_mock_screen(w, h)
            scale = get_auto_music_scale(mock_s)
            self.assertAlmostEqual(scale, exp_scale, places=3)
            calc_w = int(round(960 * scale))
            calc_h = int(round(540 * scale))
            self.assertEqual(calc_w, exp_w)
            self.assertEqual(calc_h, exp_h)

    def test_timer_widget_proportional_sizes(self):
        """Valida que o Timer Widget mantém proporção e respeita o tamanho mínimo de legibilidade."""
        cases = [
            (1280, 720, 120, 120),   # 720p: clamp mínimo de 120px
            (1920, 1080, 123, 123),  # 1080p: ~123px
            (2560, 1440, 164, 164),  # 1440p: 164px canônico atual
            (3840, 2160, 246, 246),  # 4K: 246px
        ]
        for w, h, exp_w, exp_h in cases:
            mock_s = make_mock_screen(w, h)
            tw, th = get_auto_timer_size(mock_s)
            self.assertEqual((tw, th), (exp_w, exp_h))

    def test_format_scale_percent(self):
        self.assertEqual(format_scale_percent(0.50), "100%")
        self.assertEqual(format_scale_percent(0.375), "75%")
        self.assertEqual(format_scale_percent(0.625), "125%")
        self.assertEqual(format_scale_percent(0.75), "150%")

    def test_config_manager_scale_persistence(self):
        orig = config_manager.get_music_scale()
        try:
            # Modo automático
            config_manager.set_music_scale(None)
            self.assertTrue(config_manager.is_music_scale_auto())
            self.assertIsNone(config_manager.get_music_scale())

            # Modo manual customizado
            config_manager.set_music_scale(0.625)
            self.assertFalse(config_manager.is_music_scale_auto())
            self.assertEqual(config_manager.get_music_scale(), 0.625)
            self.assertEqual(config_manager.get_effective_music_scale(), 0.625)

            # Restaura automático
            config_manager.set_music_scale(None)
            self.assertTrue(config_manager.is_music_scale_auto())
        finally:
            config_manager.set_music_scale(orig)

    def test_all_skins_live_rescaling(self):
        """Testa se todas as 4 skins de música aceitam redimensionamento dinâmico sem erros."""
        skin_classes = [VinylMusicSkin, FullCoverSkin, RippleSkin, CapaEmpilhadaSkin]
        for cls in skin_classes:
            skin = cls(scale=0.50)
            if hasattr(skin, "timer"):
                skin.timer.stop()

            # Escala inicial 0.50
            init_w, init_h = skin.width(), skin.height()
            self.assertGreater(init_w, 200)
            self.assertGreater(init_h, 100)

            # Reduz para 0.375 (75%)
            skin.set_scale(0.375, save_preference=False)
            self.assertAlmostEqual(skin.scale, 0.375, places=3)
            # O tamanho do CARTÃO segue a escala (a janela pode ter margem transparente se o tema ativo pedir)
            self.assertEqual(skin._card_size(), (int(round(skin.canvas_w * 0.375)), int(round(skin.canvas_h * 0.375))))
            self.assertEqual(skin.width(), skin._card_size()[0] + 2 * skin.art_margin)

            # Amplia para 0.75 (150%)
            skin.set_scale(0.75, save_preference=False)
            self.assertAlmostEqual(skin.scale, 0.75, places=3)
            self.assertEqual(skin._card_size(), (int(round(skin.canvas_w * 0.75)), int(round(skin.canvas_h * 0.75))))
            self.assertEqual(skin.height(), skin._card_size()[1] + 2 * skin.art_margin)

            # Clamping do range seguro (0.35 a 0.80)
            skin.set_scale(0.10, save_preference=False)
            self.assertAlmostEqual(skin.scale, 0.35, places=3)
            skin.set_scale(2.50, save_preference=False)
            self.assertAlmostEqual(skin.scale, 0.80, places=3)

            # Verificação da alça de redimensionamento no canto inferior direito
            self.assertTrue(skin.is_in_resize_grip(QPointF(skin.card_rect().right() - 5, skin.card_rect().bottom() - 5)))
            self.assertFalse(skin.is_in_resize_grip(QPointF(10, 10)))

            skin.close()
            skin.deleteLater()

    def test_resize_grip_contrast_and_corner_containment(self):
        """
        Valida que:
        1. Em fundos claros (Capa Empilhada), a alça usa tom escuro para alto contraste.
        2. Em fundos escuros (Vinil), a alça usa tom claro.
        3. A posição da alça fica estritamente contida dentro da curvatura do card (sem vazar).
        """
        import math

        # Capa Empilhada (fundo pastel claro) no tema PADRÃO: o tema salvo no PC (ex.: um com título claro, que pede
        # a alça branca) não pode decidir o resultado
        from unittest import mock
        from app.widgets.music.skins import stack_theme
        with mock.patch.object(stack_theme, "load_user_theme", lambda: stack_theme.DEFAULT_THEME):
            stacked = CapaEmpilhadaSkin(scale=0.50)
            col_stacked = sampled_grip_color(stacked)
        # Deve ser escuro (R, G, B baixos) para contraste com o card claro
        self.assertLess(col_stacked.red(), 60)
        self.assertLess(col_stacked.green(), 60)
        self.assertLess(col_stacked.blue(), 60)

        # O ponto do grip precisa estar estritamente dentro da curva circular do card
        margin = stacked.get_resize_grip_margin()
        r_screen = stacked.CARD_RADIUS * stacked.scale
        dx = r_screen - margin
        dy = r_screen - margin
        dist_from_arc_center = math.hypot(dx, dy)
        self.assertLess(dist_from_arc_center, r_screen, "Ponto da alça está fora do arco da borda do card!")

        stacked.close()
        stacked.deleteLater()

        # Vinil sem mídia: o fundo de espera segue o modo do app, e a alça segue o fundo (não a skin):
        # grafite no fundo claro, branca no escuro
        from app.core import nothing_theme
        from app.hub.theme import THEME_DARK, THEME_LIGHT
        from app.ui_components.resize_grip import DARK_INK, LIGHT_INK
        for hub, expected in ((THEME_LIGHT, DARK_INK), (THEME_DARK, LIGHT_INK)):
            with mock.patch.object(nothing_theme, "_live_hub", hub):
                probe = VinylMusicSkin(scale=0.50)
                self.assertEqual(sampled_grip_color(probe), expected, hub.mode)
                probe.close()
                probe.deleteLater()
        vinyl = VinylMusicSkin(scale=0.50)

        margin_v = vinyl.get_resize_grip_margin()
        r_v = vinyl.CARD_RADIUS * vinyl.scale
        dx_v = r_v - margin_v
        dy_v = r_v - margin_v
        dist_v = math.hypot(dx_v, dy_v)
        self.assertLess(dist_v, r_v, "Ponto da alça de vinil está fora do arco da borda!")

        vinyl.close()
        vinyl.deleteLater()

    def test_music_page_scale_slider_and_auto_chip(self):
        """O chip Automático só fica marcado no modo automático; o controle acompanha a escala efetiva."""
        from app.hub.pages import MusicPage
        from app.hub.theme import THEME_LIGHT

        orig = config_manager.get_music_scale()
        page = MusicPage(theme=THEME_LIGHT)
        try:
            config_manager.set_music_scale(None)
            page.update_scale_selection()
            self.assertEqual(page.scale_card.chips["auto"].property("selected"), "true")

            config_manager.set_music_scale(0.625)
            page.update_scale_selection()
            self.assertEqual(page.scale_card.chips["auto"].property("selected"), "false")

            # Mexer no controle sai do automático e vira escala manual
            page.scale_card._on_slider_changed(110)
            self.assertEqual(page.scale_card.chips["auto"].property("selected"), "false")
            page.scale_card._commit()
            self.assertAlmostEqual(config_manager.get_music_scale(), 0.55, places=3)
        finally:
            config_manager.set_music_scale(orig)
            page.deleteLater()

    def test_scale_percent_range_is_safe(self):
        from app.core.screen_metrics import SCALE_PCT_MAX, SCALE_PCT_MIN, pct_to_scale, scale_to_pct
        from app.widgets.music.skins.base_skin import BaseMusicSkin

        self.assertGreaterEqual(pct_to_scale(SCALE_PCT_MIN), BaseMusicSkin.MIN_SAFE_SCALE)
        self.assertLessEqual(pct_to_scale(SCALE_PCT_MAX), BaseMusicSkin.MAX_SAFE_SCALE)
        self.assertEqual(scale_to_pct(pct_to_scale(100)), 100)
        self.assertEqual(scale_to_pct(0.25), SCALE_PCT_MIN)   # automático de 720p: ponta mais próxima
        self.assertEqual(scale_to_pct(0.9), SCALE_PCT_MAX)

    def test_timer_widget_safe_bounds(self):
        """Valida que o Timer Widget respeita o range seguro de aumento proporcional."""
        from app.widgets.timer.skins.base_skin import BaseTimerSkin
        self.assertEqual(BaseTimerSkin.DEFAULT_SIZE, 164)
        self.assertLessEqual(BaseTimerSkin.MIN_WIDTH, 130)
        self.assertLessEqual(BaseTimerSkin.MAX_WIDTH, 260)
        self.assertGreaterEqual(BaseTimerSkin.MAX_WIDTH, 240)


if __name__ == "__main__":
    unittest.main()
