"""Testes da animação de espessura da barra de progresso no hover (FullCoverSkin e RippleSkin)."""

import unittest
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.ripple_skin import RippleSkin

_app = QApplication.instance() or QApplication([])
SKINS = (FullCoverSkin, RippleSkin)


class MusicBarHoverAnimationTests(unittest.TestCase):
    def test_bar_hover_expands_and_returns_with_fluent_crisp_curve(self):
        for cls in SKINS:
            with self.subTest(skin=cls.__name__):
                skin = cls(scale=0.5)
                with patch.object(skin, "isVisible", return_value=True), \
                     patch("app.widgets.music.skins.free_cover_mixin.animations_enabled", return_value=True):
                    self.assertEqual(skin._bar_hover_value(), 0.0)

                    # Hover enters bar
                    skin.hovered_btn = "bar"
                    self.assertTrue(skin._bar_hover_tick(10.000))
                    self.assertAlmostEqual(skin._bar_hover_value(), 0.0, places=4)

                    # Mid-transition (~125ms of 250ms): high initial velocity (Windows Fluent Crisp)
                    self.assertTrue(skin._bar_hover_tick(10.125))
                    mid_in = skin._bar_hover_value()
                    self.assertGreater(mid_in, 0.90)
                    self.assertLess(mid_in, 1.0)

                    # Settled at >= 250ms
                    self.assertTrue(skin._bar_hover_tick(10.260))
                    self.assertAlmostEqual(skin._bar_hover_value(), 1.0, places=4)
                    self.assertFalse(skin._bar_hover_tick(10.300))

                    # Leave widget clears hovered_btn and starts return-to-normal animation
                    skin.leaveEvent(QEvent(QEvent.Type.Leave))
                    self.assertIsNone(skin.hovered_btn)
                    self.assertTrue(skin._bar_hover_tick(10.320))
                    self.assertTrue(skin._bar_hover_tick(10.445))
                    mid_out = skin._bar_hover_value()
                    self.assertGreater(mid_out, 0.0)
                    self.assertLess(mid_out, 0.20)

                    # Settled back at 0.0
                    self.assertTrue(skin._bar_hover_tick(10.580))
                    self.assertAlmostEqual(skin._bar_hover_value(), 0.0, places=4)
                    self.assertFalse(skin._bar_hover_tick(10.620))

    def test_bar_hover_snaps_when_animations_disabled_and_paints_cleanly(self):
        for cls in SKINS:
            with self.subTest(skin=cls.__name__):
                skin = cls(scale=0.5)
                with patch("app.widgets.music.skins.free_cover_mixin.animations_enabled", return_value=False):
                    skin.hovered_btn = "bar"
                    self.assertEqual(skin._bar_hover_value(), 1.0)

                    img = QImage(skin.size(), QImage.Format.Format_ARGB32_Premultiplied)
                    img.fill(0)
                    painter = QPainter(img)
                    skin._begin_layout_frame()
                    skin._draw_bottom_controls(painter)
                    painter.end()

                    skin.hovered_btn = None
                    self.assertEqual(skin._bar_hover_value(), 0.0)
