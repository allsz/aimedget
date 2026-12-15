"""Contrato de contraste tipográfico e topografia de superfícies para todos os `HubTheme` (atuais e futuros).

Garante dois pisos distintos:
1. Tipografia (WCAG 2.x): `text`, `body` e `mute` legíveis sobre todas as superfícies de fundo.
2. Topografia / elevação (CIE L* perceptual): separação real entre fundo, cartão, borda e palco de Novidades —
   inclusive perto do preto (#000000 OLED), onde a razão WCAG fica cega e monitores de notebook sofrem black crush.
"""

from dataclasses import replace
import unittest

from PySide6.QtWidgets import QApplication

from app.core.contrast import contrast_ratio, lightness_diff, lightness_lstar
from app.hub import theme as T
from app.hub.components.whats_new_stages import stage_color

_app = QApplication.instance() or QApplication([])

ALL_HUB_THEMES = (T.THEME_LIGHT, T.THEME_DARK, T.THEME_TRUE_DARK, *T.FAMILY_THEMES)


class ThemeContrastContractTests(unittest.TestCase):
    def test_typography_wcag_across_all_surfaces(self):
        for th in ALL_HUB_THEMES:
            for surface_name in ("bg", "panel", "menu_bg", "widget_bg"):
                surface = getattr(th, surface_name)
                with self.subTest(mode=th.mode, surface=surface_name):
                    self.assertGreaterEqual(contrast_ratio(th.text, surface), 7.0)
                    self.assertGreaterEqual(contrast_ratio(th.body, surface), 4.5)
                    # Nos temas escuros exigimos AA cheio (4,5:1) também para `mute`; nos claros mantemos piso 4,0:1
                    # (o Notion Light clássico `#787774` sobre `#F7F6F3` fica em ~4,14:1).
                    mute_floor = 4.5 if th.is_dark else 4.0
                    self.assertGreaterEqual(contrast_ratio(th.mute, surface), mute_floor)

    def test_dark_surface_topography_lstar(self):
        """Cartões e bordas precisam ter degrau perceptual real (CIE ΔL*) para não sumirem em telas de baixo contraste."""
        for th in ALL_HUB_THEMES:
            with self.subTest(mode=th.mode):
                self.assertGreaterEqual(lightness_diff(th.line, th.panel), 7.0, "line vs panel")
                self.assertGreaterEqual(lightness_diff(th.line, th.menu_bg), 7.0, "line vs menu_bg")
                # Temas escuros de fundo liso (e OLEDs) precisam separar cartão do fundo da janela.
                if th.is_dark and (not th.backdrop or lightness_lstar(th.bg) < 2.0):
                    self.assertGreaterEqual(lightness_diff(th.panel, th.bg), 5.0, "panel vs bg")

    def test_whats_new_stage_separates_widgets_and_modal(self):
        """O palco de Novidades precisa recortar claramente tanto os widgets (`widget_bg`) quanto o modal (`menu_bg`)."""
        for th in ALL_HUB_THEMES:
            sc = stage_color(th).name()
            with self.subTest(mode=th.mode, stage=sc):
                self.assertGreaterEqual(lightness_diff(sc, th.widget_bg), 12.0, "stage vs widget_bg")
                self.assertGreaterEqual(lightness_diff(sc, th.menu_bg), 7.0, "stage vs menu_bg")
                if th.is_dark:
                    # Legendas do carrossel ("Clima", "Desempenho", "Mixer") pintadas sobre o palco escuro
                    self.assertGreaterEqual(contrast_ratio(th.mute, sc), 4.5, "mute on dark stage")

    def test_future_dark_or_oled_theme_gets_safe_stage_automatically(self):
        """Um tema escuro novo (mesmo OLED preto puro) já nasce com palco separado automaticamente."""
        future_oled = replace(
            T.THEME_TRUE_DARK,
            mode="future_cobalt_oled",
            bg="#000000",
            panel="#121620",
            menu_bg="#10141D",
            text="#F2F6FF",
        )
        sc = stage_color(future_oled).name()
        self.assertGreaterEqual(lightness_diff(sc, future_oled.widget_bg), 12.0)
        self.assertGreaterEqual(lightness_diff(sc, future_oled.menu_bg), 7.0)


if __name__ == "__main__":
    unittest.main()
