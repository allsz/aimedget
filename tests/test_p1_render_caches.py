"""Testes de fidelidade de pixel e cache de pintura (P1 + Truque 1 do Outono):
- AnchorPreviewStage (quadro de repouso em QPixmap)
- PerformanceCard Minimal (campo de degradê suavizado em QPixmap no deslize de 1 Hz)
- BatteryCard (camada estática em QPixmap durante pulso de carga a 30 FPS)
- DotField (degradê pré-misturado em passada única no tema Outono)
"""

import sys
import unittest
from unittest import mock

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from app.hub.backdrop import BACKDROPS, ramp_for
from app.hub.components.anchor_preview_stage import AnchorPreviewStage
from app.hub.components.dot_field import DotGrid
from app.hub.theme import AUTUMN_THEMES, THEME_LIGHT, THEME_TRUE_DARK, autumn_theme
from app.services.battery.models import KIND_MOUSE, KIND_PHONE, BatteryDevice
from app.widgets.battery.card_painter import THEME_DARK, paint_battery_card
from app.widgets.battery.card_state import BatteryState
from app.widgets.performance import minimal_skin as ms


def _image_diff_stats(a: QImage, b: QImage) -> tuple[int, float]:
    """(diferença máxima por canal 0..255, diferença média por canal) em ARGB32 pré-multiplicado (o que aparece na tela)."""
    ia = a.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    ib = b.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    ba = bytes(ia.constBits())
    bb = bytes(ib.constBits())
    assert len(ba) == len(bb) and len(ba) > 0
    diffs = [abs(x - y) for x, y in zip(ba, bb)]
    return max(diffs), sum(diffs) / len(diffs)


class P1RenderCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_anchor_preview_stage_rest_cache_is_pixel_exact_and_reused(self):
        stage = AnchorPreviewStage("both", "ring", THEME_TRUE_DARK)
        stage.move(200, 200)   # fora do ponteiro (0, 0) do offscreen para testar o estado em repouso
        stage.resize(340, 68)
        stage.show()
        self.app.processEvents()
        stage._hovered = False
        stage._animating = False
        stage._clock.stop()
        try:
            # 1ª pintura popula o cache; 2ª reutiliza sem chamar _paint_scene de novo
            cached_img = stage.grab().toImage()
            self.assertIsNotNone(stage._rest_pm)
            with mock.patch.object(stage, "_paint_scene", wraps=stage._paint_scene) as spy:
                again_img = stage.grab().toImage()
                self.assertEqual(spy.call_count, 0)

            # Compara pixel a pixel com pintura direta sem cache
            direct = QPixmap(stage.size())
            direct.fill(Qt.GlobalColor.transparent)
            p = QPainter(direct)
            stage._paint_scene(p, float(stage.width()), float(stage.height()))
            p.end()
            # Na captura do widget sem fundo transparente, comparamos o _rest_pm diretamente com `direct`
            max_d, mean_d = _image_diff_stats(stage._rest_pm.toImage(), direct.toImage())
            self.assertEqual(max_d, 0)
            self.assertEqual(mean_d, 0.0)
            self.assertEqual(_image_diff_stats(cached_img, again_img)[0], 0)

            # Trocar estilo ou tema invalida o cache
            stage.set_theme(THEME_LIGHT)
            self.assertIsNone(stage._rest_pm)
        finally:
            stage.close()
            stage.deleteLater()

    def test_minimal_perf_gradient_cache_matches_direct_render_while_gliding(self):
        ms._grad_cache.clear()
        ms._grad_seen.clear()
        vals = [0.25 + 0.45 * ((i * 7 % 11) / 10.0) for i in range(ms.N)]
        color = QColor("#1EA0E6")
        rect = QRectF(0.0, 0.0, 280.0, 220.0)

        def render_frame(frac: float, clear_cache: bool) -> QImage:
            if clear_cache:
                ms._grad_cache.clear()
                ms._grad_seen.clear()
            pm = QPixmap(300, 240)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.translate(10.0, 10.0)
            ms.draw_graph(p, vals, frac, color, 1.0, 0.0, rect)
            p.end()
            return pm.toImage()

        # Frame 1 (direto) + Frame 2 (promove para cache) + Frame 3 (lê do cache com novo frac)
        render_frame(0.10, clear_cache=False)
        render_frame(0.30, clear_cache=False)
        self.assertEqual(len(ms._grad_cache), 1)
        with mock.patch.object(ms, "_render_gradient_field", wraps=ms._render_gradient_field) as spy:
            cached_img = render_frame(0.65, clear_cache=False)
            self.assertEqual(spy.call_count, 0)

        direct_img = render_frame(0.65, clear_cache=True)
        # 1) Posição inteira no eixo X (sem reamostragem subpixel): virtualmente idêntico pixel a pixel
        step = rect.width() / (ms.N - 3)
        frac_int = (round(-step) / (-step)) - 1.0  # faz origin.x() cair exatamente num pixel inteiro
        cached_int = render_frame(frac_int, clear_cache=False)
        direct_int = render_frame(frac_int, clear_cache=True)
        max_int, mean_int = _image_diff_stats(cached_int.copy(25, 0, 250, 240), direct_int.copy(25, 0, 250, 240))
        self.assertLess(mean_int, 0.2)
        self.assertLessEqual(max_int, 10)

        # 2) Deslize fracionário (frac=0.65): com a linha também assada no QPixmap (19x mais rápido),
        # só existe a diferença subpixel de antialiasing bilinear nas bordas de 2 px da linha (< 0,3% por canal)
        render_frame(0.10, clear_cache=False)
        render_frame(0.30, clear_cache=False)
        with mock.patch.object(ms, "_render_gradient_field", wraps=ms._render_gradient_field) as spy:
            cached_img = render_frame(0.65, clear_cache=False)
            self.assertEqual(spy.call_count, 0)
        direct_img = render_frame(0.65, clear_cache=True)
        _max_all, mean_all = _image_diff_stats(cached_img, direct_img)
        self.assertLess(mean_all, 0.8)

    def test_battery_card_static_cache_matches_direct_across_pulse_phases(self):
        state = BatteryState(base_w=210.0, base_h=183.4, animated=True)
        state.set_devices([
            BatteryDevice(id="ajazz:1", name="AJAZZ Mouse", kind=KIND_MOUSE, percent=70.0, charging=True, source="ajazz"),
            BatteryDevice(id="kde:1", name="Galaxy S21", kind=KIND_PHONE, percent=82.0, charging=False, source="kdeconnect"),
        ])
        state._settle_all()
        self.assertFalse(state.busy())

        rect = QRectF(0.0, 0.0, 210.0, 183.4)
        cache: dict = {}

        def draw(now: float, use_cache: bool) -> QImage:
            pm = QPixmap(210, 184)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            paint_battery_card(p, rect, state, theme=THEME_DARK, now=now, cache=cache if use_cache else None)
            p.end()
            return pm.toImage()

        # Várias fases do pulso de carga: todas batem com o desenho direto e reutilizam o mesmo pixmap
        first_img = draw(0.0, use_cache=True)
        base_pm = cache["pm"]
        self.assertEqual(len(cache["dots"]), 1)
        for now in (0.0, 0.45, 0.90, 1.35):
            cached = draw(now, use_cache=True)
            self.assertIs(cache["pm"], base_pm)   # nunca reconstruído durante o pulso!
            direct = draw(now, use_cache=False)
            max_d, mean_d = _image_diff_stats(cached, direct)
            self.assertLessEqual(max_d, 2, f"now={now}")
            self.assertLess(mean_d, 0.05, f"now={now}")

        # Mudou carga -> invalida e redesenha
        state.set_devices([
            BatteryDevice(id="ajazz:1", name="AJAZZ Mouse", kind=KIND_MOUSE, percent=75.0, charging=True, source="ajazz"),
            BatteryDevice(id="kde:1", name="Galaxy S21", kind=KIND_PHONE, percent=82.0, charging=False, source="kdeconnect"),
        ])
        state._settle_all()
        updated = draw(0.0, use_cache=True)
        self.assertIsNot(cache["pm"], base_pm)
        self.assertGreater(_image_diff_stats(first_img, updated)[0], 0)

    def test_autumn_dot_field_preblended_card_gradient_matches_two_pass_film(self):
        for mode_key in AUTUMN_THEMES:
            for backdrop in BACKDROPS:
                theme = autumn_theme(mode_key, backdrop)
                ramp = ramp_for(theme.mode, theme.backdrop)
                grid = DotGrid(nav_safe=True, overscan=0)
                grid.set_ramp(ramp)
                grid.set_size(QSize(900, 760))
                plain = grid.plain_pixmap(1.0)

                origin_y = 180.0
                card_w, card_h = 200, 300
                # Referência: 2 passadas antigas (plain + película alpha)
                ref = QPixmap(card_w, card_h)
                ref.fill(Qt.GlobalColor.transparent)
                p = QPainter(ref)
                p.drawPixmap(QRectF(0, 0, card_w, card_h), plain, QRectF(0, origin_y, card_w, card_h))
                r, g, b, a = ramp.card
                film = QColor(r, g, b)
                film.setAlphaF(a)
                p.fillRect(QRectF(0, 0, card_w, card_h), film)
                p.end()

                # Novo: 1 passada pré-misturada (card_gradient)
                fast = QPixmap(card_w, card_h)
                fast.fill(Qt.GlobalColor.transparent)
                p = QPainter(fast)
                p.fillRect(QRectF(0, 0, card_w, card_h), QBrush(grid.card_gradient(origin_y)))
                p.end()

                max_d, mean_d = _image_diff_stats(ref.toImage(), fast.toImage())
                self.assertLessEqual(max_d, 2, (theme.mode, backdrop))
                self.assertLess(mean_d, 0.4, (theme.mode, backdrop))


if __name__ == "__main__":
    unittest.main()
