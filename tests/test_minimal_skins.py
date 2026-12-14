"""
Skins Mínimas do Clima e do Desempenho (mockups/minimal-skins.html): o hover do Clima, a subida/inclinação/descida
do gráfico, a troca "Rolo", a página "Todos" e o formato livre. Cada movimento: anima (não pula), termina limpo e,
sem animações do Windows, acontece na hora.
"""

import copy
import sys
import unittest
from unittest import mock

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication

from app.core import minimal_motion as mm
from app.core.config_manager import config_manager
from app.hub.theme import THEME_DARK
from app.services.fps_service import FpsReading
from app.services.performance_service import PerformanceSnapshot
from app.widgets.performance import minimal_skin as ms
from app.widgets.performance.card_state import PerformanceState, SKIN_FLUENT, SKIN_MINIMAL
from app.widgets.weather import font_skins
from app.widgets.weather.card_state import MIN_ICON_DUR, MIN_SHIFT_DUR, CardState


class _ConfigSandbox(unittest.TestCase):
    """Nada vai para a configuração do usuário: grava na memória e volta ao fim."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self._data = copy.deepcopy(config_manager._data)
        patcher = mock.patch.object(config_manager, "_save", lambda *a, **k: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        config_manager._data = self._data


# --- Clima ---

class WeatherHover(unittest.TestCase):
    def test_hover_animates_and_ends_clean(self):
        st = CardState()
        st.hover.set(True, 10.0, animate=True)
        mid = st.hover.icon.value(10.0 + MIN_ICON_DUR / 2)
        self.assertTrue(0.0 < mid < 1.0)
        self.assertTrue(0.0 < st.hover.shift.value(10.0 + MIN_SHIFT_DUR / 2) < 1.0)
        self.assertTrue(st.transitions_busy(10.0 + 0.1))
        end = 10.0 + MIN_SHIFT_DUR + 0.01
        self.assertEqual(st.hover.icon.value(end), 1.0)
        self.assertEqual(st.hover.shift.value(end), 1.0)
        self.assertFalse(st.hover.busy(end))

    def test_leaving_midway_turns_back_without_a_jump(self):
        st = CardState()
        st.hover.set(True, 0.0, animate=True)
        t = MIN_ICON_DUR * 0.4
        before = st.hover.icon.value(t)
        st.hover.set(False, t, animate=True)
        self.assertAlmostEqual(st.hover.icon.value(t), before, places=6)
        self.assertLess(st.hover.icon.value(t + 0.05), before)
        self.assertEqual(st.hover.icon.value(t + MIN_ICON_DUR), 0.0)

    def test_without_animations_hover_is_instant(self):
        st = CardState()
        st.hover.set(True, 0.0, animate=False)
        self.assertEqual(st.hover.icon.value(0.0), 1.0)
        self.assertFalse(st.hover.busy(0.0))


class WeatherCardMinimal(_ConfigSandbox):
    def make(self):
        from app.widgets.weather.weather_card import WeatherCard
        card = WeatherCard()
        card.state.skin_id = font_skins.MINIMAL_SKIN
        card.apply_skin_shape()
        self.addCleanup(card.deleteLater)
        return card

    def test_minimal_has_its_own_free_shape_and_glass_keeps_the_fixed_card(self):
        config_manager.set_weather("card_shape_minimal", None)
        card = self.make()
        self.assertEqual(card.card_shape(), (280.0, 252.0))
        card.state.skin_id = font_skins.DEFAULT_SKIN
        card.apply_skin_shape()
        self.assertEqual(card.card_shape(), (300.0, 262.0))

    def test_corner_drag_changes_width_and_height_apart_and_is_remembered(self):
        config_manager.set_weather("card_shape_minimal", None)
        card = self.make()
        card.set_scale(1.0)
        card.move(200, 200)
        card.show()
        self.addCleanup(card.hide)
        r = card.card_rect()
        grip = QPointF(r.right() - 6, r.bottom() - 6)
        g0 = card.mapToGlobal(grip)
        for etype, pos, buttons in ((QEvent.Type.MouseButtonPress, grip, Qt.MouseButton.LeftButton),
                                    (QEvent.Type.MouseMove, grip + QPointF(60, -40), Qt.MouseButton.LeftButton),
                                    (QEvent.Type.MouseButtonRelease, grip + QPointF(60, -40), Qt.MouseButton.NoButton)):
            QApplication.sendEvent(card, QMouseEvent(etype, pos, g0 + (pos - grip), Qt.MouseButton.LeftButton, buttons,
                                                     Qt.KeyboardModifier.NoModifier))
        w, h = card.card_shape()
        self.assertGreater(w, 280.0)
        self.assertLess(h, 252.0)
        self.assertEqual(card.scale(), 1.0)   # o texto não muda de tamanho
        self.assertEqual(config_manager.get_weather("card_shape_minimal"), [round(w, 1), round(h, 1)])
        self.assertTrue(card.has_custom_shape())

    def test_group_match_changes_only_one_side(self):
        card = self.make()
        card.set_scale(1.0)
        w0, h0 = card.card_shape()
        card.match_card_size(target_h=200.0)
        self.assertEqual(card.card_shape(), (w0, 200.0))

    def test_idle_minimal_card_asks_for_no_frames(self):
        card = self.make()
        card.state.animated = True
        self.assertFalse(card._card_needs_frames(card.now()))
        card.state.hover.set(True, card.now(), animate=False)
        self.assertTrue(card._card_needs_frames(card.now()))   # o ícone à vista tem vida própria

    def test_tabs_do_not_catch_clicks(self):
        card = self.make()
        self.assertFalse(card._on_card_press(QPointF(150.0, 220.0)))
        self.assertFalse(card._grip_blocked(QPointF(270.0, 240.0)))


# --- Desempenho ---

def _state(**kw) -> PerformanceState:
    st = PerformanceState(skin_id=SKIN_MINIMAL, animated=True, **kw)
    return st


def _snap(cpu=40.0, gpu=55.0, ram=50.0, vram=30.0) -> PerformanceSnapshot:
    return PerformanceSnapshot(cpu_pct=cpu, gpu_pct=gpu, ram_pct=ram, vram_pct=vram, ram_used_gb=16.0,
                               ram_total_gb=32.0, vram_used_gb=3.6, vram_total_gb=12.0)


class PerfRiseInclineFall(unittest.TestCase):
    def test_first_reading_rises_to_half_then_inclines_to_the_reading(self):
        st = _state()
        view = ms.MinimalPerfView()
        st.minimal = view
        view.sync(st, 280, 252, 0.0, True)
        self.assertEqual(view.tracks["cpu"].state, "off")
        self.assertEqual(view.shown("cpu", 0.0).meas, 0.0)   # "—"
        st.push(_snap(cpu=80.0))
        view.sync(st, 280, 252, 0.1, True)
        self.assertEqual(view.tracks["cpu"].state, "rise")
        mid = view.shown("cpu", 0.1 + ms.RISE_HOLD / 2).vals[0]
        self.assertTrue(0.0 < mid < 0.5 + 0.05)
        t = 0.1 + ms.RISE_HOLD + 0.01
        view.sync(st, 280, 252, t, True)
        tr = view.tracks["cpu"]
        self.assertEqual(tr.state, "live")
        self.assertIsNotNone(tr.incline)
        self.assertAlmostEqual(tr.vals[0], 0.5)          # a metade esquerda fica nos 50%
        self.assertAlmostEqual(tr.vals[-1], 0.8)         # a ponta inclina até a leitura
        half = view.shown("cpu", t + 0.1)
        self.assertTrue(0.0 < half.meas < 1.0)           # "—" cruzando com o número
        done = t + mm.MORPH_CURVE.duration + 0.01
        self.assertEqual(view.shown("cpu", done).meas, 1.0)
        self.assertIsNone(tr.incline)

    def test_game_closed_falls_to_the_floor_and_back_to_the_dash(self):
        st = _state(fps_enabled=True)
        for v in (120.0, 130.0, 140.0):
            st.push_fps(FpsReading(fps=v), now=0.0)
        view = ms.MinimalPerfView()
        view.sync(st, 280, 252, 0.0, True)
        self.assertEqual(view.tracks["fps"].state, "live")
        st.push_fps(FpsReading(fps=None), now=1.0)
        view.sync(st, 280, 252, 1.0, True)
        self.assertEqual(view.tracks["fps"].state, "fall")
        self.assertTrue(view.busy(1.1))
        view.sync(st, 280, 252, 1.0 + mm.SETTLE_CURVE.duration + 0.01, True)
        self.assertEqual(view.tracks["fps"].state, "off")
        self.assertEqual(view.shown("fps", 3.0).meas, 0.0)

    def test_without_animations_the_reading_shows_at_once(self):
        st = _state()
        view = ms.MinimalPerfView()
        view.sync(st, 280, 252, 0.0, False)
        st.push(_snap(cpu=30.0))
        view.sync(st, 280, 252, 0.01, False)
        tr = view.tracks["cpu"]
        self.assertEqual(tr.state, "live")
        self.assertIsNone(tr.incline)
        self.assertEqual(view.shown("cpu", 0.01).meas, 1.0)

    def test_value_texts(self):
        st = _state()
        st.latest = _snap()
        self.assertEqual(ms.value_text("cpu", 0.42, st), "42%")
        self.assertEqual(ms.value_text("ram", 0.5, st), "16.0 GB")   # só o que está em uso
        self.assertEqual(ms.value_text("fps", 0.5, st, 144.0), "72")


class PerfPagesAndLayout(unittest.TestCase):
    def live_state(self, **kw):
        st = _state(**kw)
        for _ in range(5):
            st.push(_snap())
        return st

    def test_rolo_between_metrics_animates_and_ends_clean(self):
        st = self.live_state()
        view = ms.MinimalPerfView()
        view.sync(st, 280, 252, 0.0, True)
        st.select("gpu", now=0.0)
        view.sync(st, 280, 252, 0.016, True)
        self.assertIsNotNone(view.trans)
        self.assertTrue(view.busy(0.1))
        view.sync(st, 280, 252, 0.016 + mm.SLIDE_CURVE.duration + 0.01, True)
        self.assertIsNone(view.trans)
        self.assertEqual(view.cur, "gpu")

    def test_rolo_is_skipped_without_animations(self):
        st = self.live_state()
        view = ms.MinimalPerfView()
        view.sync(st, 280, 252, 0.0, False)
        st.select("gpu", now=None)
        view.sync(st, 280, 252, 0.016, False)
        self.assertIsNone(view.trans)
        self.assertEqual(view.cells["gpu"].a, 1.0)
        self.assertEqual(view.cells["cpu"].a, 0.0)

    def test_all_page_picks_the_arrangement_by_shape(self):
        self.assertEqual(ms.multi_layout(280, 252), "grid")
        self.assertEqual(ms.multi_layout(580, 150), "row")
        self.assertEqual(ms.multi_layout(200, 480), "col")
        self.assertEqual(ms.multi_layout(200, 480, "grid"), "grid")
        self.assertNotIn(ms.ALL, ms.pages(True, 200, 170))   # pequeno demais: some
        self.assertEqual(ms.pages(False, 280, 252), ["cpu", "gpu", "ram", "vram", ms.ALL])

    def test_cells_slide_into_the_grid_and_settle(self):
        st = self.live_state()
        view = ms.MinimalPerfView()
        view.sync(st, 280, 252, 0.0, True)
        st.minimal_all = True
        t, widths = 0.0, []
        for _ in range(90):
            t += 1 / 60
            view.sync(st, 280, 252, t, True)
            widths.append(view.cells["cpu"].r[2].x)
        self.assertEqual(view.layout, "grid")
        self.assertTrue(0.5 < widths[2] < 1.0)                       # no meio do caminho
        self.assertAlmostEqual(widths[-1], 0.5, places=3)            # assentou
        self.assertAlmostEqual(view.cells["gpu"].a, 1.0, places=2)
        self.assertFalse(view.busy(t + 1.0) and view.trans)

    def test_column_fifth_row_opens_without_a_dent(self):
        """A 5ª fileira do FPS abre e as quatro células só encolhem (sem encolher-e-crescer)."""
        st = self.live_state(fps_enabled=True)
        st.minimal_all = True
        view = ms.MinimalPerfView()
        view.sync(st, 200, 480, 0.0, True)
        st.push_fps(FpsReading(fps=100.0), now=0.0)
        t, heights = 0.0, []
        for _ in range(80):
            t += 1 / 60
            view.sync(st, 200, 480, t, True)
            heights.append(view.cells["vram"].r[3].x * 480.0)   # px do cartão
        self.assertGreater(view.fps_row.x, 0.99)
        # A SLIDE assenta com um passar do ponto de ~0,04 px: abaixo de 0,1 px não é dente que se veja
        self.assertTrue(all(b <= a + 0.1 for a, b in zip(heights, heights[1:])), heights)
        self.assertLess(heights[-1], 0.25 * 480.0)


class PerfCardMinimal(_ConfigSandbox):
    def make(self, **kw):
        from app.widgets.performance.performance_card import PerformanceCard
        config_manager.set_performance("card_shape_minimal", None)   # o tamanho de sempre, não o do usuário
        config_manager.set_performance("minimal_layout", "auto")
        card = PerformanceCard(skin_id=SKIN_MINIMAL, **kw)
        card.apply_skin_shape()
        self.addCleanup(card.deleteLater)
        return card

    def test_scrolling_walks_the_pages_and_ends_on_all(self):
        card = self.make()
        picked = []
        card.metric_selected.connect(lambda m: (picked.append(m), card.state.select(m, now=card.now())))
        for _ in range(4):
            card.step_minimal_page(1)
        self.assertEqual(picked, ["gpu", "ram", "vram"])
        self.assertTrue(card.state.minimal_all)
        card.step_minimal_page(1)
        self.assertFalse(card.state.minimal_all)
        self.assertEqual(picked[-1], "cpu")

    def test_too_small_for_all_returns_to_the_metric(self):
        card = self.make()
        card.set_minimal_all(True)
        card.set_card_shape(200.0, 170.0)
        self.assertFalse(card.state.minimal_all)
        self.assertFalse(config_manager.get_performance("minimal_all"))

    def test_skin_switch_restores_the_fixed_card(self):
        card = self.make()
        self.assertEqual(card.card_shape(), ms.DEFAULT_SHAPE)
        card.set_skin(SKIN_FLUENT)
        self.assertEqual(card.card_shape(), (300.0, 262.0))


class PerfPainting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_the_100_line_sits_as_far_below_the_name_as_the_name_sits_from_the_top(self):
        r = QRectF(0, 0, 280, 252)
        cap_top = ms.LABEL_BASE - ms.cell_font(r).ink_ascent("H")       # topo das maiúsculas, do topo da célula
        line_top = ms.y_full(r) - ms.LINE_W / 2.0                       # topo do traço em 100%
        self.assertAlmostEqual(line_top - ms.LABEL_BASE, cap_top, places=6)
        self.assertGreater(cap_top, 15.0)

    def test_every_color_mode_paints(self):
        from app.widgets.performance.card_painter import paint_performance_card
        for mode in ms.COLOR_MODES:
            st = _state()
            st.minimal_color = mode
            for _ in range(5):
                st.push(_snap())
            img = QImage(280, 252, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(0)
            p = QPainter(img)
            paint_performance_card(p, QRectF(0, 0, 280, 252), st, now=0.0, hub_theme=THEME_DARK, shape=(280, 252))
            p.end()
            want = ms.metric_color("cpu", mode, THEME_DARK)
            # A linha passa pela borda direita na cor escolhida (perto do pé, onde os 40% ficam)
            found = any(abs(img.pixelColor(270, y).hue() - want.hue()) < 12 and img.pixelColor(270, y).saturation() > 120
                        for y in range(60, 250))
            self.assertTrue(found, mode)


class PerfColorMorph(unittest.TestCase):
    """Trocar a cor do gráfico: a tinta das linhas vai de uma cor à outra; o cartão nunca dissolve."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _painted(self, st, now):
        img = QImage(280, 252, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        ms.paint_minimal(p, QRectF(0, 0, 280, 252), st, now, THEME_DARK, (280, 252))
        p.end()
        return img

    def test_the_line_color_morphs_and_ends_on_the_new_color(self):
        st = _state()
        st.minimal_color = "blue"
        for _ in range(5):
            st.push(_snap())
        self._painted(st, 0.0)
        view = st.minimal
        view.begin_color_change(1.0, animated=True)
        st.minimal_color = "accent"
        a = ms.metric_color("cpu", "blue", THEME_DARK)
        b = ms.metric_color("cpu", "accent", THEME_DARK)
        self.assertNotEqual(a.rgb(), b.rgb())
        self.assertTrue(view.busy(1.0 + ms.COLOR_MORPH_S / 2))
        mid = view.color("cpu", "accent", THEME_DARK, 1.0 + ms.COLOR_MORPH_S / 2)
        self.assertNotIn(mid.rgb(), (a.rgb(), b.rgb()))           # anima, não pula
        # O fundo do cartão fica inteiro em todos os quadros (sem dissolver)
        for k in (0.0, 0.25, 0.5, 0.75):
            img = self._painted(st, 1.0 + ms.COLOR_MORPH_S * k)
            self.assertEqual(img.pixelColor(140, 6).alpha(), 255)
        end = 1.0 + ms.COLOR_MORPH_S + 0.01
        self.assertEqual(view.color("cpu", "accent", THEME_DARK, end).rgb(), b.rgb())
        self.assertFalse(view.color_morphing(end))

    def test_without_animations_the_color_changes_at_once(self):
        st = _state()
        for _ in range(5):
            st.push(_snap())
        self._painted(st, 0.0)
        st.minimal.begin_color_change(1.0, animated=False)
        b = ms.metric_color("cpu", "accent", THEME_DARK)
        self.assertEqual(st.minimal.color("cpu", "accent", THEME_DARK, 1.0).rgb(), b.rgb())
        self.assertFalse(st.minimal.color_morphing(1.0))


class PerfColorController(_ConfigSandbox):
    def test_changing_the_color_never_photographs_the_card(self):
        from app.widgets.performance.performance_controller import PerformanceWidgetController
        ctrl = PerformanceWidgetController()
        self.addCleanup(ctrl.skin.close)
        ctrl.skin.state.skin_id = SKIN_MINIMAL
        ctrl.skin.state.minimal_color = "blue"
        ctrl.skin.grab()
        with mock.patch.object(type(ctrl.skin), "isVisible", lambda self: True), \
                mock.patch("app.core.widget_animator.animations_enabled", lambda: True):
            ctrl.set_minimal_color("metric")
        self.assertIsNone(ctrl.skin._skin_swap_prev)              # nada de foto dissolvendo por cima
        self.assertEqual(ctrl.skin.state.minimal_color, "metric")
        self.assertTrue(ctrl.skin.state.minimal.color_morphing(ctrl.skin.now()))


# --- Tema do app e troca de skin ---

class FollowsTheAppTheme(unittest.TestCase):
    """O Hub avisa da troca de tema: as Mínimas (que sempre pintam com o app) redesenham na hora, sem hover."""

    def _notify(self, **controllers):
        from types import SimpleNamespace
        from app.hub.service_bridge import HubServiceBridge
        HubServiceBridge.on_theme_changed(SimpleNamespace(**controllers), THEME_DARK)

    def test_minimal_weather_repaints(self):
        from types import SimpleNamespace
        skin = mock.Mock()
        self._notify(weather_controller=SimpleNamespace(active_skin_name=font_skins.MINIMAL_SKIN, skin=skin))
        skin.update.assert_called()

    def test_minimal_performance_repaints(self):
        from types import SimpleNamespace
        skin = mock.Mock()
        self._notify(performance_controller=SimpleNamespace(active_skin_name=SKIN_MINIMAL, skin=skin))
        skin.update.assert_called()


class SwitchIntoAndOutOfMinimal(_ConfigSandbox):
    """Trocar de skin com tamanhos diferentes: nada cortado na borda da janela; a Mínima nasce do tamanho da antiga e
    assenta no dela quando o efeito acaba ("Live settle")."""

    def make(self):
        from app.widgets.weather.weather_card import WeatherCard
        card = WeatherCard()
        card.set_scale(1.0)
        card.state.skin_id = font_skins.DEFAULT_SKIN
        card.apply_skin_shape()
        self.addCleanup(card.deleteLater)
        return card

    def _switch(self, card, skin_id):
        card.begin_skin_switch()
        card.state.skin_id = skin_id
        card.apply_skin_shape()

    def _finish_effect(self, card):
        card._skin_swap_t0 = card.now() - 10.0
        card._on_frame()

    def test_minimal_is_born_at_the_old_size_and_settles_after_the_effect(self):
        config_manager.set_weather("card_shape_minimal", None)
        card = self.make()
        self.assertEqual(card.card_shape(), (300.0, 262.0))
        with mock.patch.object(type(card), "isVisible", lambda self: True), \
                mock.patch("app.ui_components.floating_card.animations_enabled", lambda: True):
            self._switch(card, font_skins.MINIMAL_SKIN)
            self.assertIsNotNone(card._skin_swap_prev)
            self.assertEqual(card.card_shape(), (300.0, 262.0))   # nasce do tamanho da antiga: nada é cortado
            self.assertFalse(card.is_shape_animating())
            self._finish_effect(card)
            self.assertTrue(card.is_shape_animating())             # e só então vai ao dela, na mola
            self.assertEqual(card._shape_to, (280.0, 252.0))
            card._shape_anim.finish()
        self.assertEqual(card.card_shape(), (280.0, 252.0))
        self.assertIsNone(card._skin_swap_room)

    def test_a_bigger_minimal_keeps_window_room_until_the_effect_ends(self):
        config_manager.set_weather("card_shape_minimal", [420.0, 330.0])
        card = self.make()
        with mock.patch.object(type(card), "isVisible", lambda self: True), \
                mock.patch("app.ui_components.floating_card.animations_enabled", lambda: True):
            self._switch(card, font_skins.MINIMAL_SKIN)
            self._finish_effect(card)
            card._shape_anim.finish()
            self.assertEqual(card.card_shape(), (420.0, 330.0))
            big = (card.width(), card.height())
            self._switch(card, font_skins.DEFAULT_SKIN)
            # Primeiro troca a skin mantendo o tamanho da antiga (nada cortado); só depois encolhe na mola
            self.assertEqual(card.card_shape(), (420.0, 330.0))
            self.assertEqual((card.width(), card.height()), big)
            self.assertFalse(card.is_shape_animating())
            self.assertFalse(card.grab().isNull())
            self._finish_effect(card)
            self.assertTrue(card.is_shape_animating())
            self.assertEqual(card._shape_to, (300.0, 262.0))
            card._shape_anim.finish()
        m = 2.0 * card.margin()
        self.assertEqual(card.card_shape(), (300.0, 262.0))
        self.assertEqual((card.width(), card.height()), (int(round(300 + m)), int(round(262 + m))))

    def test_smaller_minimal_to_fixed_switches_skin_first_then_grows_in_steps(self):
        """Regressão de performanceSkinChange.mp4: saindo de uma Mínima menor para Nothing Dot (300x262),
        primeiro troca a skin no tamanho menor e só depois cresce passo a passo até 300x262."""
        from app.widgets.performance.card_state import SKIN_NOTHING_DOT
        from app.widgets.performance.performance_card import PerformanceCard

        config_manager.set_performance("card_shape_minimal", [210.0, 200.0])
        card = PerformanceCard(scale=1.0, skin_id=SKIN_MINIMAL)
        card.apply_skin_shape()
        self.addCleanup(card.deleteLater)
        self.assertEqual(card.card_shape(), (210.0, 200.0))

        with mock.patch.object(type(card), "isVisible", lambda self: True), \
                mock.patch("app.ui_components.floating_card.animations_enabled", lambda: True):
            card.begin_skin_switch()
            card.set_skin(SKIN_NOTHING_DOT)
            # Fase 1: efeito de troca de skin acontece no tamanho antigo (210x200), sem pular direto para 300x262
            self.assertEqual(card.card_shape(), (210.0, 200.0))
            self.assertFalse(card.is_shape_animating())
            # A pintura fixa preenche todo o retângulo transitório (210x200) sem faixa transparente embaixo
            img = card.grab().toImage()
            r = card.card_rect()
            sample_y = int(round(r.bottom() - 8))
            sample_x = int(round(r.center().x()))
            self.assertGreater(img.pixelColor(sample_x, sample_y).alpha(), 200)

            # Fase 2: ao terminar o efeito, anima passo a passo de 210x200 até 300x262
            self._finish_effect(card)
            self.assertTrue(card.is_shape_animating())
            self.assertEqual(card._shape_to, (300.0, 262.0))
            card._shape_anim.finish()
        self.assertEqual(card.card_shape(), (300.0, 262.0))

    def test_stacked_neighbor_moves_in_steps_when_growing_from_minimal_to_fixed(self):
        """Com outro widget ancorado acima na stack (alinhado à direita), trocar Mínima menor -> Nothing Dot
        não teleporta o vizinho durante a troca de skin e o conduz em passos durante o crescimento."""
        import time
        from PySide6.QtCore import QRectF
        from PySide6.QtWidgets import QApplication, QWidget
        from app.core.anchor_geometry import Rect
        from app.core.anchor_manager import anchor_manager
        from app.widgets.performance.card_state import SKIN_NOTHING_DOT
        from app.widgets.performance.performance_card import PerformanceCard

        class _Neighbor(QWidget):
            ANCHOR_KEY = "battery"
            def __init__(self):
                super().__init__()
                self.setFixedSize(220, 140)
            def card_rect(self):
                return QRectF(0, 0, self.width(), self.height())
            def rest_pos(self):
                return self.pos()
            def card_origin(self):
                return self.pos()
            def move_card_to(self, x, y):
                self.move(int(round(x)), int(round(y)))
            def anchor_card_radius(self):
                return 20.0

        mgr = anchor_manager()
        old_screens = mgr._screen_areas
        area = Rect.of(0, 0, 1400, 900)
        mgr._screen_areas = lambda: [(area, area)]
        self.addCleanup(setattr, mgr, "_screen_areas", old_screens)

        neighbor = _Neighbor()
        neighbor.move(500, 200)
        neighbor.show()
        self.addCleanup(neighbor.close)
        mgr.register(neighbor)

        config_manager.set_performance("card_shape_minimal", [210.0, 200.0])
        card = PerformanceCard(scale=1.0, skin_id=SKIN_MINIMAL)
        card.apply_skin_shape()
        card.move_card_to(510, 355)
        card.show()
        self.addCleanup(card.close)
        self.addCleanup(lambda: mgr.detach(card))
        QApplication.processEvents()

        with mock.patch("app.core.anchor_manager.animations_enabled", return_value=False):
            # Alinha pela borda direita (align=2) sem igualar tamanho: crescer a largura move o vizinho acima
            mgr.align_widgets(neighbor, axis="y", align=2, match_size=False, save=False)
        QApplication.processEvents()
        start_x = neighbor.card_origin().x()

        with mock.patch("app.ui_components.floating_card.animations_enabled", lambda: True), \
                mock.patch("app.core.anchor_manager.animations_enabled", lambda: True):
            card.begin_skin_switch()
            card.set_skin(SKIN_NOTHING_DOT)
            QApplication.processEvents()
            # Durante a troca de skin o tamanho ainda é 210x200: o vizinho acima NÃO pula
            self.assertEqual(card.card_shape(), (210.0, 200.0))
            self.assertEqual(neighbor.card_origin().x(), start_x)

            # Termina o efeito de skin -> inicia o crescimento em passos
            self._finish_effect(card)
            self.assertTrue(card.is_shape_animating())
            seen_x = [neighbor.card_origin().x()]
            seen_w = [round(card.card_shape()[0])]
            end = time.perf_counter() + 3.0
            while card.is_shape_animating() and time.perf_counter() < end:
                QApplication.processEvents()
                seen_x.append(neighbor.card_origin().x())
                seen_w.append(round(card.card_shape()[0]))
                time.sleep(0.008)
            QApplication.processEvents()
            seen_x.append(neighbor.card_origin().x())
            seen_w.append(round(card.card_shape()[0]))

        self.assertEqual(card.card_shape(), (300.0, 262.0))
        self.assertGreater(len(set(seen_w)), 3)
        self.assertGreater(len(set(seen_x)), 3)
        self.assertEqual(seen_w, sorted(seen_w))

    def test_without_animations_the_minimal_takes_its_size_at_once(self):
        config_manager.set_weather("card_shape_minimal", None)
        card = self.make()
        with mock.patch.object(type(card), "isVisible", lambda self: True), \
                mock.patch("app.ui_components.floating_card.animations_enabled", lambda: False):
            self._switch(card, font_skins.MINIMAL_SKIN)
        self.assertIsNone(card._skin_swap_prev)
        self.assertEqual(card.card_shape(), (280.0, 252.0))


if __name__ == "__main__":
    unittest.main()
