"""Testes de fidelidade visual e comportamento das otimizações da Camada 1:
- 1A: SkinSwitchTile (cache QPixmap em repouso)
- 1B: DotField / _AutumnScrollLayer (Cached-Card Scroll no tema Outono)
- 1C: WeatherCard (_paint_backdrop soft-sky QPixmap cache com refresh ~6,7 Hz)
- 1D: PerformanceCard Minimal (faixa completa do gráfico — degradê + linha — em 1 drawPixmap)
- 1E: FrameClock (escalonamento de fase de assinantes lentos em vblanks distintos)
"""

import sys
import time
import unittest
from unittest import mock

from PySide6.QtCore import QEventLoop, QObject, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from app.core.frame_clock import FrameTimer, frame_clock
from app.hub.components.skin_switch_grid import SkinSwitchTile
from app.hub.hub_window import AimedgetHubWindow
from app.hub.theme import THEME_LIGHT, THEME_TRUE_DARK, autumn_theme
from app.widgets.performance import minimal_skin as ms
from app.widgets.weather import card_painter as wx_cp
from app.widgets.weather import conditions as wx_cond
from app.widgets.weather.card_state import CardState


def _image_diff_stats(a: QImage, b: QImage) -> tuple[int, float]:
    ia = a.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    ib = b.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    ba = bytes(ia.constBits())
    bb = bytes(ib.constBits())
    assert len(ba) == len(bb) and len(ba) > 0
    diffs = [abs(x - y) for x, y in zip(ba, bb)]
    return max(diffs), sum(diffs) / len(diffs)


def _run_loop(ms_wait: int):
    loop = QEventLoop()
    QTimer.singleShot(ms_wait, loop.quit)
    loop.exec()


class _FakePhase:
    def __init__(self, period=1.0 / 60.0):
        self.period = period
        self.t0 = time.perf_counter()

    def sample(self):
        return self.t0, self.period, time.perf_counter()


class Camada1CacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    # --- 1A: SkinSwitchTile ---

    def test_1a_skin_switch_tile_rest_cache_exact_and_invalidates(self):
        tile = SkinSwitchTile("clean", "Clean", THEME_TRUE_DARK, selected=True)
        tile.resize(150, 94)
        tile.show()
        self.app.processEvents()
        tile._clock.stop()
        try:
            # 1ª pintura popula _rest_pm; 2ª reutiliza sem chamar _paint_tile
            tile.grab()
            self.assertIsNotNone(tile._rest_pm)
            with mock.patch.object(tile, "_paint_tile", wraps=tile._paint_tile) as spy:
                tile.grab()
                self.assertEqual(spy.call_count, 0)

            # Compara _rest_pm pixel a pixel com pintura direta
            direct = QPixmap(tile._rest_pm.size())
            direct.setDevicePixelRatio(tile._rest_pm.devicePixelRatio())
            direct.fill(Qt.GlobalColor.transparent)
            p = QPainter(direct)
            try:
                tile._paint_tile(p, tile._theme)
            finally:
                p.end()
            max_d, mean_d = _image_diff_stats(tile._rest_pm.toImage(), direct.toImage())
            self.assertEqual(max_d, 0)
            self.assertEqual(mean_d, 0.0)

            # Invalidação em tema, texto, seleção e tamanho
            tile.set_theme(THEME_LIGHT)
            self.assertIsNone(tile._rest_pm)
            tile.grab()
            self.assertIsNotNone(tile._rest_pm)
            tile.setText("Fade")
            self.assertIsNone(tile._rest_pm)
            tile.grab()
            tile.set_selected(False, animated=False)
            self.assertIsNone(tile._rest_pm)
            tile.grab()
            old_pm = tile._rest_pm
            tile.resize(170, 94)
            self.app.processEvents()
            self.assertIsNot(tile._rest_pm, old_pm)

            # Durante animação (relógio ativo) não reutiliza nem sobrescreve _rest_pm
            tile.grab()
            self.assertIsNotNone(tile._rest_pm)
            tile._clock.start(16)
            try:
                with mock.patch.object(tile, "_paint_tile", wraps=tile._paint_tile) as spy:
                    tile.grab()
                    self.assertGreaterEqual(spy.call_count, 1)
            finally:
                tile._clock.stop()
        finally:
            tile.close()
            tile.deleteLater()

    # --- 1B: DotField StageCard sem setClipPath + zero sumiço de QGraphicsOpacityEffect na BatteryPage ---

    def test_1b_autumn_stage_brush_exact_and_battery_page_opacity_cards_stay_visible(self):
        from app.core.config_manager import config_manager
        from PySide6.QtGui import QBrush, QPainterPath, QTransform
        hub_cfg = dict(config_manager._data.get("hub", {}))
        with mock.patch.object(config_manager, "_save"):
            win = AimedgetHubWindow()
            win.resize(1000, 700)
            win.show()
            for _ in range(5):
                self.app.processEvents()
            try:
                win._apply_theme(autumn_theme("dark", "outono"))
                for _ in range(3):
                    self.app.processEvents()

                # 1) Caminho rápido QBrush(full_pm) no StageCard bate pixel a pixel com setClipPath + grid.paint
                grid = win.dot_field._grid
                dpr = win.devicePixelRatioF() or 1.0
                grid._ensure(dpr)
                origin = QPoint(240, 140)
                w_sz, h_sz = 200, 120
                r = QRectF(0.0, 0.0, w_sz, h_sz).adjusted(0.5, 0.5, -0.5, -0.5)

                fast_pm = QPixmap(int(w_sz * dpr), int(h_sz * dpr))
                fast_pm.setDevicePixelRatio(dpr)
                fast_pm.fill(Qt.GlobalColor.transparent)
                p = QPainter(fast_pm)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                br = QBrush(grid._full)
                br.setTransform(QTransform.fromScale(1.0 / dpr, 1.0 / dpr))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(br)
                p.setBrushOrigin(-origin)
                p.drawRoundedRect(r, 8.0, 8.0)
                p.end()

                ref_pm = QPixmap(int(w_sz * dpr), int(h_sz * dpr))
                ref_pm.setDevicePixelRatio(dpr)
                ref_pm.fill(Qt.GlobalColor.transparent)
                p = QPainter(ref_pm)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                path = QPainterPath()
                path.addRoundedRect(r, 8.0, 8.0)
                p.setClipPath(path, Qt.ClipOperation.IntersectClip)
                p.translate(-origin)
                grid.paint(p, QRectF(origin.x(), origin.y(), w_sz, h_sz), dpr)
                p.end()

                max_d, mean_d = _image_diff_stats(fast_pm.toImage(), ref_pm.toImage())
                self.assertLessEqual(max_d, 2)
                self.assertLess(mean_d, 0.05)

                # 2) Regressão hub_blinking.mp4: na página Baterias (cards com QGraphicsOpacityEffect),
                # rolar ida e volta nunca desabilita updates nem faz sumir _label_cell / _count_row
                if hasattr(win, "_select_page"):
                    win._select_page("battery")
                for _ in range(3):
                    self.app.processEvents()
                page = win.stack.currentWidget()
                self.assertTrue(page.content_widget.updatesEnabled())
                for y in (260, 0, 180, 0):
                    page.scroll.verticalScrollBar().setValue(y)
                    self.app.processEvents()
                self.assertTrue(page.content_widget.updatesEnabled())
                if hasattr(page, "_label_cell"):
                    self.assertTrue(page._label_cell.isVisible())
                    self.assertTrue(page._label_cell.updatesEnabled())
                if hasattr(page, "_count_row"):
                    self.assertTrue(page._count_row.isVisible())
                    self.assertTrue(page._count_row.updatesEnabled())
            finally:
                win._theme_gen += 1
                win.close()
                win.deleteLater()
                self.app.processEvents()
                config_manager._data["hub"] = hub_cfg

    # --- 1C: WeatherCard soft-sky cache ---

    def test_1c_weather_soft_sky_cache_throttles_drift_and_passes_flash_and_crossfade(self):
        state = CardState(animated=True)
        state.sky.current = wx_cond.RAIN
        cache: dict = {}

        def draw(now: float, use_cache: bool = True) -> QImage:
            pm = QPixmap(int(wx_cp.CARD_W), int(wx_cp.CARD_H))
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            wx_cp._paint_backdrop(p, state, now, cache if use_cache else None)
            p.end()
            return pm.toImage()

        # 1ª pintura cria soft_pm; dentro de SOFT_REFRESH_S (150 ms) reutiliza sem chamar paint_sky_soft
        with mock.patch.object(wx_cp, "paint_sky_soft", wraps=wx_cp.paint_sky_soft) as spy:
            draw(1.00)
            self.assertEqual(spy.call_count, 1)
            self.assertIn("soft_pm", cache)
            pm_ref = cache["soft_pm"]
            for t_now in (1.03, 1.06, 1.10, 1.13):
                draw(t_now)
            self.assertEqual(spy.call_count, 1)
            self.assertIs(cache["soft_pm"], pm_ref)
            # Após SOFT_REFRESH_S (0.15 s), atualiza a deriva das manchas
            draw(1.16)
            self.assertEqual(spy.call_count, 2)

        # Em tempestade (relâmpago), nunca congela o clarão
        state.sky.current = wx_cond.THUNDERSTORM
        with mock.patch.object(wx_cp, "paint_sky_soft", wraps=wx_cp.paint_sky_soft) as spy:
            draw(2.00)
            draw(2.03)
            self.assertEqual(spy.call_count, 2)

        # Durante crossfade entre cenas, atualiza todo quadro
        state.sky.set(wx_cond.SUNNY, 2.0)
        state.sky.set(wx_cond.RAIN, 3.0)
        with mock.patch.object(wx_cp, "paint_sky_soft", wraps=wx_cp.paint_sky_soft) as spy:
            draw(3.10)
            draw(3.13)
            self.assertGreaterEqual(spy.call_count, 4)

    # --- 1D: PerformanceCard Minimal (degradê recortado em cache + linha vetorial subpixel a 60 Hz) ---

    def test_1d_minimal_perf_cached_glide_skips_clip_path_and_keeps_subpixel_line(self):
        ms._grad_cache.clear()
        ms._grad_seen.clear()
        vals = [0.25 + 0.45 * ((i * 7 % 11) / 10.0) for i in range(ms.N)]
        color = QColor("#1EA0E6")
        rect = QRectF(0.0, 0.0, 280.0, 220.0)

        def paint_once(frac: float) -> QImage:
            pm = QPixmap(300, 240)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.translate(10.0, 10.0)
            ms.draw_graph(p, vals, frac, color, 1.0, 0.0, rect)
            p.end()
            return pm.toImage()

        paint_once(0.10)
        paint_once(0.30)
        self.assertEqual(len(ms._grad_cache), 1)

        # No 3º frame (deslize no cache): 0 chamadas a setClipPath (degradê já recortado) e linha vetorial ao vivo
        pm = QPixmap(300, 240)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(10.0, 10.0)
        with mock.patch.object(p, "drawPolyline", wraps=p.drawPolyline) as poly_spy, \
             mock.patch.object(p, "setClipPath", wraps=p.setClipPath) as clip_spy:
            ms.draw_graph(p, vals, 0.65, color, 1.0, 0.0, rect)
            self.assertEqual(clip_spy.call_count, 0)
            self.assertEqual(poly_spy.call_count, 1)
        p.end()

        # Passos subpixel de 60 Hz (0,02 * ~9 px = 0,18 px/frame): cada quadro precisa mudar suavemente (0 degraus inteiros!)
        f0 = paint_once(0.40)
        f1 = paint_once(0.42)
        f2 = paint_once(0.44)
        self.assertGreater(_image_diff_stats(f0, f1)[0], 0)
        self.assertGreater(_image_diff_stats(f1, f2)[0], 0)

    def test_1d_performance_minimal_returns_to_60hz_when_battery_saver_off(self):
        from app.widgets.performance import performance_card as pc_mod
        from app.widgets.performance.performance_card import PerformanceCard
        card = PerformanceCard(skin_id="minimal")
        try:
            with mock.patch.object(pc_mod, "is_battery_saver_enabled", return_value=False):
                self.assertLessEqual(card._ambient_interval_ms(), 17)
            with mock.patch.object(pc_mod, "is_battery_saver_enabled", return_value=True):
                self.assertGreaterEqual(card._ambient_interval_ms(), 33)
            with mock.patch.object(pc_mod, "is_battery_saver_enabled", return_value=False):
                self.assertLessEqual(card._ambient_interval_ms(), 17)
        finally:
            card.close()
            card.deleteLater()

    # --- 1E: FrameClock phase staggering ---

    def test_1e_frame_clock_staggers_slow_subscribers_across_vblanks(self):
        clock = frame_clock()
        saved = (clock._phase, clock._phase_checked, clock._phase_retry_at, clock._vblank_s)
        others, clock._subs = clock._subs, []
        clock._retime()
        phase = _FakePhase(1.0 / 60.0)
        clock._phase, clock._phase_checked, clock._phase_retry_at, clock._vblank_s = phase, True, 0.0, 0.0
        owner = QObject()
        a, b = FrameTimer(owner), FrameTimer(owner)
        ticks_a: list[int] = []
        ticks_b: list[int] = []
        a.timeout.connect(lambda: ticks_a.append(clock.ticks))
        b.timeout.connect(lambda: ticks_b.append(clock.ticks))
        try:
            a.start(33)
            b.start(33)
            # Verifica imediatamente que _stagger separou as fases em ~1 vblank (~16,7 ms)
            self.assertGreaterEqual(abs(b._due - a._due), 0.012)
            _run_loop(650)
        finally:
            a.stop()
            b.stop()
            clock._phase, clock._phase_checked, clock._phase_retry_at, clock._vblank_s = saved
            clock._vblank_mode = False
            clock._subs.extend(s for s in others if s._active and s not in clock._subs)
            clock._retime()

        self.assertGreaterEqual(len(ticks_a), 4)
        self.assertGreaterEqual(len(ticks_b), 4)
        # Sem 1E, 100% dos disparos colidem; com 1E, a grande maioria cai em vblanks distintos
        collisions = len(set(ticks_a) & set(ticks_b))
        self.assertLessEqual(collisions, max(3, len(ticks_a) // 3), f"a={ticks_a} b={ticks_b}")

    # --- Pacote Rápido: Performance label cache, DotGrid.card_strip, PillSwitch/PillButton, HotkeyService ---

    def test_2a_minimal_perf_label_cache_matches_direct_render(self):
        from app.widgets.performance.card_state import PerformanceState
        from app.services.performance_service import PerformanceSnapshot
        ms._label_cache.clear()
        state = PerformanceState()
        state.push(PerformanceSnapshot(
            cpu_pct=42.0, gpu_pct=19.0, ram_pct=65.0, ram_used_gb=5.2, ram_total_gb=8.0,
            vram_pct=12.0, vram_used_gb=0.5, vram_total_gb=4.0,
        ))
        view = ms.MinimalPerfView()
        view.sync(state, 280.0, 252.0, 1.0, True)
        d = view.shown("cpu", 1.0)
        rect = QRectF(0.0, 0.0, 134.0, 120.0)
        ink = QColor("#FFFFFF")

        # Caminho cacheado (2 chamadas: 1ª popula, 2ª lê do cache)
        def paint_label(dy: float) -> QImage:
            pm = QPixmap(160, 60)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            p.translate(8.0, 6.0)
            ms.draw_label(p, view, "cpu", dy, 1.0, rect, d, ink, state, 0.5)
            p.end()
            return pm.toImage()

        cached1 = paint_label(0.0)
        self.assertEqual(len(ms._label_cache), 1)
        cached2 = paint_label(0.0)
        self.assertEqual(_image_diff_stats(cached1, cached2)[0], 0)
        # Compara com caminho direto (dy=0.011 força caminho direto; diferença vertical de 0,01 px é nula)
        direct = paint_label(0.011)
        max_d, mean_d = _image_diff_stats(cached1, direct)
        self.assertLessEqual(max_d, 6)
        self.assertLess(mean_d, 0.05)

    def test_2b_pill_switch_and_pill_button_rest_caches_are_pixel_exact(self):
        from app.hub.components.pill_switch import PillSwitch
        from app.hub.components.tab_pill import ChipGroup

        sw = PillSwitch(checked=True, theme=THEME_TRUE_DARK)
        sw.resize(44, 26)
        sw.show()
        self.app.processEvents()
        try:
            sw.grab()
            self.assertIsNotNone(sw._rest_pm)
            with mock.patch.object(sw, "_paint_switch", wraps=sw._paint_switch) as spy:
                sw.grab()
                self.assertEqual(spy.call_count, 0)
            direct = QPixmap(sw._rest_pm.size())
            direct.setDevicePixelRatio(sw._rest_pm.devicePixelRatio())
            direct.fill(Qt.GlobalColor.transparent)
            p = QPainter(direct)
            try:
                sw._paint_switch(p)
            finally:
                p.end()
            self.assertEqual(_image_diff_stats(sw._rest_pm.toImage(), direct.toImage())[0], 0)
        finally:
            sw.close()
            sw.deleteLater()

        grp = ChipGroup([("a", "Um"), ("b", "Dois")], lambda _k: None, THEME_TRUE_DARK, selected="a", segmented=True)
        grp.resize(220, 36)
        grp.show()
        self.app.processEvents()
        try:
            btn = grp.buttons["a"]
            grp.grab()
            self.assertIsNotNone(btn._rest_pm)
            with mock.patch.object(btn, "_paint_button", wraps=btn._paint_button) as spy:
                grp.grab()
                self.assertEqual(spy.call_count, 0)
        finally:
            grp.close()
            grp.deleteLater()

    def test_2c_config_manager_async_save_flushes_cleanly_on_reload(self):
        import os
        import tempfile
        from app.core.config_manager import ConfigManager
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(filename="async_test.json")
            cfg.config_dir = tmp
            cfg.config_path = os.path.join(tmp, "async_test.json")
            cfg.set("probe_key", "valor_ok")
            # Recarregar imediatamente pelo mesmo caminho dá flush automático antes de ler
            reloaded = ConfigManager(filename="async_test.json")
            reloaded.config_dir = tmp
            reloaded.config_path = cfg.config_path
            reloaded._data = reloaded._load()
            self.assertEqual(reloaded.get("probe_key"), "valor_ok")

    def test_2d_hotkey_service_runs_on_dedicated_thread_and_toggle_music_reenables(self):
        from app.services.hotkey_service import HotkeyService
        from app.hub.service_bridge import HubServiceBridge
        hs = HotkeyService()
        try:
            self.assertIsNotNone(hs._thread)
            self.assertTrue(hs._thread.is_alive())
            self.assertNotEqual(hs._thread.name, "MainThread")
            fired = []
            hs.register("test_act", "Win+Alt+M", lambda: fired.append(1))
            hs._on_dispatch("test_act")
            self.assertEqual(fired, [1])
        finally:
            hs.cleanup()

        # toggle_music_widget reativa quando o módulo estava desligado
        fake_ctrl = mock.MagicMock()
        fake_ctrl.is_shown.return_value = False
        fake_ctrl.is_enabled = False
        fake_ctrl.is_hiding.return_value = False
        fake_ctrl.skin = mock.MagicMock()
        bridge = mock.MagicMock()
        bridge.music_controller = fake_ctrl
        HubServiceBridge.toggle_music_widget(bridge)
        bridge.set_music_widget_enabled.assert_called_once_with(True)
        fake_ctrl.show.assert_called_once_with(is_manual=True)

    # --- Plano 1 Outono: tile periódico, strip 1D, rebuild async, PreviewStage compacto e scroll pacing ---

    def test_plan1_periodic_tile_zero_horizontal_rebuild_and_1d_plain_strip(self):
        from PySide6.QtCore import QSize
        from app.hub.backdrop import FULL, ramp_for
        from app.hub.components.dot_field import DotGrid, OVERSCAN_PX, TILE_W, ridge

        # Periodicidade exata em TILE_W e inteiro exato em todos os fatores de DPI do Windows
        for x in (0.0, 13.5, 197.0, 512.25, 727.9):
            self.assertAlmostEqual(ridge(x), ridge(x + TILE_W), places=12)
        for dpr in (1.0, 1.25, 1.5, 1.75, 2.0):
            self.assertEqual(TILE_W * dpr, round(TILE_W * dpr))

        grid = DotGrid(nav_safe=True, overscan=OVERSCAN_PX)
        grid.set_ramp(ramp_for("autumn_dark", FULL))
        grid.set_size(QSize(900, 700))
        grid._ensure(1.0)
        base_full = grid._full
        self.assertEqual(grid._plain.width(), 1)
        self.assertEqual(grid._full.width(), int(TILE_W))

        # Redimensionamento horizontal até 4K (3840 px) reutiliza o MESMO ladrilho (0 rebuilds!)
        for w in (1280, 1920, 2560, 3840):
            grid.set_size(QSize(w, 700))
            grid._ensure(1.0)
            self.assertIs(grid._full, base_full)
            self.assertFalse(grid.is_stale())

    def test_plan1_async_settle_worker_updates_height_off_thread(self):
        from PySide6.QtCore import QEventLoop, QTimer
        from PySide6.QtWidgets import QStackedWidget, QWidget
        from app.hub.components import dot_field as df
        from app.hub.theme import THEME_AUTUMN_DARK

        shell = QWidget()
        sidebar, stack = QWidget(shell), QStackedWidget(shell)
        stack.addWidget(QWidget())
        shell.resize(900, 600)
        shell.show()
        try:
            field = df.DotField(shell, sidebar, stack)
            field._async_settle = True
            field.set_theme(THEME_AUTUMN_DARK)
            field.grid._ensure(1.0)
            old_full = field.grid._full

            shell.resize(900, 760)
            self.assertTrue(field.grid.is_stale())
            self.assertIs(field.grid._full, old_full)   # não trava durante o arrasto

            loop = QEventLoop()
            QTimer.singleShot(df.SETTLE_MS + 350, loop.quit)
            loop.exec()
            self.assertFalse(field.grid.is_stale())
            self.assertEqual(field.grid._built_h, 760)
            self.assertIsNot(field.grid._full, old_full)
        finally:
            shell.close()

    def test_plan1_preview_stage_tight_cache_skips_horizontal_resize_rerenders(self):
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QImage
        from app.hub.components.preview_stage import PreviewStage
        from app.hub.theme import THEME_DARK
        from app.widgets.timer import init_timer_spec

        stage = PreviewStage(spec=init_timer_spec(), theme=THEME_DARK)
        stage.resize(260, 128)
        stage.show()
        try:
            img = QImage(stage.size(), QImage.Format.Format_ARGB32_Premultiplied)
            renders = []
            orig = stage._render_preview_pixmap

            def spy(w, h, dpr):
                renders.append((w, h))
                return orig(w, h, dpr)

            stage._render_preview_pixmap = spy
            stage.render(img)
            self.assertEqual(len(renders), 1)

            # Alargar a janela (mesma altura 128 px -> mesma escala da miniatura): 0 re-renders!
            for nw in (320, 400, 520, 640):
                stage.resize(nw, 128)
                stage.render(QImage(QSize(nw, 128), QImage.Format.Format_ARGB32_Premultiplied))
            self.assertEqual(len(renders), 1)

            # Estreitar abaixo da largura natural (escala realmente diminui): re-renderiza 1 vez
            stage.resize(90, 128)
            stage.render(QImage(QSize(90, 128), QImage.Format.Format_ARGB32_Premultiplied))
            self.assertEqual(len(renders), 2)
        finally:
            stage.close()

    def test_plan1_dot_field_pauses_parting_grass_during_scroll_and_resumes_after(self):
        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QStackedWidget, QWidget
        from app.hub.base_page import BaseHubPage
        from app.hub.components import dot_field as df
        from app.hub.theme import THEME_AUTUMN_DARK

        shell = QWidget()
        sidebar, stack = QWidget(shell), QStackedWidget(shell)
        page = BaseHubPage("T", "S", THEME_AUTUMN_DARK, stack)
        stack.addWidget(page)
        shell.resize(900, 600)
        shell.show()
        try:
            with mock.patch.object(df, "animations_enabled", return_value=True):
                field = df.DotField(shell, sidebar, stack)
                field.set_theme(THEME_AUTUMN_DARK)
                field._point(QPointF(400.0, 300.0))
                self.assertTrue(field.is_animating())

                page.scroll._smooth.scroll_started.emit()
                self.assertFalse(field.is_animating())

                page.scroll._smooth.scroll_finished.emit()
                self.assertTrue(field.is_animating())
                field._timer.stop()
        finally:
            shell.close()


if __name__ == "__main__":
    unittest.main()
