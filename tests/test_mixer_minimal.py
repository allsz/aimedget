"""
Visual "Mínima" do Mixer (layout "type", app/widgets/volume_mixer/type_skin.py; protótipo mockups/minimal-mixer.html,
ideia 09 "Tipografia"): só texto, arrastar o número para os lados, clique no nome = mudo.
"""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import QApplication

from app.core.app_theme import minimal_mixer_theme_from_hub, mixer_theme_from_hub
from app.core.config_manager import config_manager
from app.core.i18n import t
from app.core.typography import init_app_font
from app.hub.theme import THEME_DARK, THEME_LIGHT, THEME_TRUE_DARK
from app.services.audio_mixer_service import AppAudioSession
from app.widgets.volume_mixer import mixer_flyout as mf
from app.widgets.volume_mixer import theme as mx_theme
from app.widgets.volume_mixer import type_skin
from app.widgets.volume_mixer.theme import DEFAULT_THEME, MINIMAL_ID, theme_from_dict

_app = QApplication.instance() or QApplication([])
init_app_font()

MIN = minimal_mixer_theme_from_hub(THEME_DARK)


def _mouse(fly, kind, pos: QPointF, button=Qt.MouseButton.LeftButton):
    buttons = Qt.MouseButton.NoButton if kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.MouseMove) else button
    if kind == QEvent.Type.MouseMove:
        button = Qt.MouseButton.NoButton
    return QMouseEvent(kind, QPointF(pos), QPointF(fly.mapToGlobal(pos.toPoint())), button, buttons,
                       Qt.KeyboardModifier.NoModifier)


class ThemeTests(unittest.TestCase):
    def test_minimal_follows_the_app_with_the_minimal_card(self):
        for hub in (THEME_LIGHT, THEME_DARK, THEME_TRUE_DARK):
            with self.subTest(hub.mode):
                th = minimal_mixer_theme_from_hub(hub)
                self.assertEqual(th.layout, "type")
                self.assertEqual(th.radius, type_skin.RADIUS)
                self.assertEqual(th.card_bg.name(), QColor(hub.widget_bg).name())
                self.assertEqual(th.card_bg.alpha(), 255)
                self.assertEqual(th.accent, mixer_theme_from_hub(hub).accent)   # "Destaque": a cor do app
                self.assertIs(th, minimal_mixer_theme_from_hub(hub))           # mesmo objeto (o loader depende disso)
        # fundo preto: o anel de 10% separa o cartão da tela (a mesma regra do Clima e do Desempenho mínimos)
        self.assertGreater(minimal_mixer_theme_from_hub(THEME_TRUE_DARK).border.alpha(), 0)
        self.assertEqual(minimal_mixer_theme_from_hub(THEME_DARK).border.alpha(), 0)

    def test_layout_key_in_a_theme_file(self):
        self.assertEqual(theme_from_dict({"layout": "type"}).layout, "type")
        self.assertEqual(theme_from_dict({}).layout, "fluent")
        self.assertEqual(theme_from_dict({"layout": "torto"}).layout, "fluent")


class LoaderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = (config_manager.config_dir, config_manager.config_path, config_manager._data.get("themes"))
        config_manager.config_dir = self._tmp.name
        config_manager.config_path = os.path.join(self._tmp.name, "settings.json")
        config_manager._data["themes"] = {"mixer": "default"}
        mx_theme.loader.reset()

    def tearDown(self):
        config_manager.config_dir, config_manager.config_path = self._old[0], self._old[1]
        config_manager._data.pop("themes", None)
        if self._old[2] is not None:
            config_manager._data["themes"] = self._old[2]
        mx_theme.loader.reset()
        self._tmp.cleanup()

    def test_minimal_is_a_builtin_next_to_the_others(self):
        loader = mx_theme.loader
        ids = [th.id for th in loader.list_themes()]
        self.assertEqual(ids[:3], ["app", "default", MINIMAL_ID])
        self.assertTrue(loader.is_builtin(MINIMAL_ID))
        self.assertTrue(loader.is_protected(MINIMAL_ID))
        self.assertEqual(loader.extra_title_key(MINIMAL_ID), "skin_minimal")
        self.assertIsNone(loader.extra_title_key("default"))
        loader.set_active(MINIMAL_ID)
        self.assertEqual(loader.load().layout, "type")
        self.assertEqual(loader.theme_for(MINIMAL_ID).layout, "type")

    def test_a_folder_with_the_same_name_does_not_hide_it(self):
        folder = os.path.join(mx_theme.loader.themes_dir(), MINIMAL_ID)
        os.makedirs(folder)
        with open(os.path.join(folder, "theme.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "Impostor"}, f)
        names = [th.name for th in mx_theme.loader.list_themes() if th.id == MINIMAL_ID]
        self.assertEqual(names, [""])
        mx_theme.loader.set_active(MINIMAL_ID)
        self.assertEqual(mx_theme.loader.load().layout, "type")

    def test_gallery_title(self):
        from app.hub.components.theme_gallery import ThemeGalleryCard
        from app.hub.theme import THEME_LIGHT as HUB
        from app.widgets.volume_mixer.theme_specs import make_theme_spec
        card = ThemeGalleryCard(mx_theme.loader, "mixer", make_theme_spec, lambda: None, HUB)
        self.addCleanup(card.deleteLater)
        self.assertEqual(card._cards[MINIMAL_ID]._spec.title, t("skin_minimal"))
        card.grab()   # a miniatura da "Mínima" pinta sem erro

    def test_thumbnail_is_measured_in_its_own_theme(self):
        from app.widgets.volume_mixer.specs import _get_headless_volume_mixer
        from app.widgets.volume_mixer.theme_specs import make_theme_spec
        fluent = make_theme_spec("default", "", DEFAULT_THEME).natural_size(DEFAULT_THEME)
        minimal = make_theme_spec(MINIMAL_ID, "", MIN).natural_size(MIN)
        self.assertGreater(minimal.height(), fluent.height() + 20)
        self.assertEqual(_get_headless_volume_mixer().HEADER_H, mf.VolumeMixerFlyout.FLUENT_METRICS["HEADER_H"])


class FlyoutTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(mf, "load_user_theme", return_value=MIN)
        patch.start()
        self.addCleanup(patch.stop)
        self.fly = mf.VolumeMixerFlyout()
        self.fly._click_timer.stop()
        icon = QImage(32, 32, QImage.Format.Format_ARGB32)
        icon.fill(0xFF3AA0FF)
        self.fly.on_sessions_updated([
            AppAudioSession(app_id=f"a{i}", name=f"App {i}", volume=40, is_muted=False, icon=icon) for i in range(3)])
        self.master, self.apps, self.mutes, self.app_mutes = [], [], [], []
        self.fly.master_volume_dragged.connect(self.master.append)
        self.fly.app_volume_dragged.connect(lambda a, v: self.apps.append((a, v)))
        self.fly.master_mute_toggled.connect(lambda: self.mutes.append(1))
        self.fly.app_mute_toggled.connect(self.app_mutes.append)
        self.fly.show_osd(50, False)
        self.fly._slide_t = self.fly._slide_target_t = 1.0
        self.addCleanup(self._close)

    def _close(self):
        self.fly.hide()
        self.fly._anim_timer.stop()
        self.fly.deleteLater()

    def _expand(self):
        self.fly.toggle_expanded()
        self.fly._expand_t = 1.0
        self.fly._anim_card_h = self.fly._target_expanded_height()

    def _press(self, pos, button=Qt.MouseButton.LeftButton):
        self.fly.mousePressEvent(_mouse(self.fly, QEvent.Type.MouseButtonPress, pos, button))

    def _move(self, pos):
        self.fly.mouseMoveEvent(_mouse(self.fly, QEvent.Type.MouseMove, pos))

    def _release(self, pos):
        self.fly.mouseReleaseEvent(_mouse(self.fly, QEvent.Type.MouseButtonRelease, pos))

    def _master_number(self) -> QPointF:
        card = self.fly._card_rect()
        return QPointF(card.right() - 40.0, card.top() + 40.0)

    def _master_label(self) -> QPointF:
        card = self.fly._card_rect()
        return QPointF(card.left() + type_skin.PAD_X + 10.0, card.top() + 55.0)

    def _row_point(self, index, x_from_right=40.0) -> QPointF:
        card = self.fly._card_rect()
        y = self.fly._list_rows_top(card.top()) + type_skin.ROW_PITCH * index + type_skin.ROW_PITCH / 2
        return QPointF(card.right() - x_from_right, y)

    def _run(self, seconds: float, sample=None):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < seconds:
            self.fly._on_tick()
            if sample:
                sample()
            time.sleep(0.004)

    def test_metrics_follow_the_layout(self):
        self.assertEqual(self.fly.HEADER_H, type_skin.HEADER_H)
        self.assertEqual(self.fly._anim_card_h, type_skin.METRICS["COLLAPSED_H"])
        self.fly._apply_theme_now(DEFAULT_THEME)
        self.assertEqual(self.fly.HEADER_H, 48.5)
        self.assertEqual(self.fly._anim_card_h, 50.0)

    def test_dragging_sideways_changes_the_master_volume(self):
        start = self._master_number()
        self._press(start)
        self._move(start + QPointF(2.0, 0.0))           # menos que a folga: ainda é clique
        self.assertEqual(self.master, [])
        self._move(start + QPointF(40.0, 0.0))
        self._release(start + QPointF(40.0, 0.0))
        self.assertEqual(self.master[-1], 70)            # 50 + 40 px x 0,5
        self.assertEqual(self.mutes, [])
        self.assertFalse(self.fly.master_slider.is_dragging)
        self.assertIsNone(self.fly._scrub)

    def test_drag_clamps_to_0_and_100(self):
        start = self._master_number()
        self._press(start)
        self._move(start - QPointF(500.0, 0.0))
        self._release(start)
        self.assertEqual(self.master[-1], 0)

    def test_click_on_the_name_mutes_and_on_the_number_does_not(self):
        self._press(self._master_number())
        self._release(self._master_number())
        self.assertEqual(self.mutes, [])
        self._press(self._master_label())
        self._release(self._master_label())
        self.assertEqual(self.mutes, [1])

    def test_dragging_a_muted_channel_unmutes_it(self):
        self.fly.on_master_volume_changed(50, True)
        start = self._master_number()
        self._press(start)
        self._move(start + QPointF(20.0, 0.0))
        self._move(start + QPointF(30.0, 0.0))
        self._release(start + QPointF(30.0, 0.0))
        self.assertEqual(self.mutes, [1])   # uma vez só

    def test_app_rows_drag_mute_and_wheel(self):
        self._expand()
        p = self._row_point(1)
        self._press(p)
        self._move(p - QPointF(20.0, 0.0))
        self._release(p - QPointF(20.0, 0.0))
        self.assertEqual(self.apps[-1], ("a1", 30))
        card = self.fly._card_rect()
        label = QPointF(card.left() + type_skin.PAD_X + 8.0, p.y())
        self._press(label)
        self._release(label)
        self.assertEqual(self.app_mutes, ["a1"])
        ev = QWheelEvent(self._row_point(2), QPointF(self.fly.mapToGlobal(self._row_point(2).toPoint())),
                         QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                         Qt.ScrollPhase.NoScrollPhase, False)
        self.fly.wheelEvent(ev)
        self.assertEqual(self.apps[-1], ("a2", 42))

    def test_right_click_opens_the_device_drawers(self):
        self._press(self._master_number(), Qt.MouseButton.RightButton)
        self.assertTrue(self.fly._master_drawer.is_routing_open)
        self._expand()
        self.fly._master_drawer.reset_routing()
        self._press(self._row_point(0), Qt.MouseButton.RightButton)
        self.assertTrue(self.fly._rows[0].is_routing_open)

    def test_chevron_only_with_the_mouse_on_the_card(self):
        card = self.fly._card_rect()
        chev = type_skin.chevron_rect(card).center()
        self._press(chev)                                   # invisível: não abre
        self._release(chev)
        self.assertFalse(self.fly.is_expanded)
        with mock.patch.object(type_skin, "ease_out_cubic", lambda x: x):
            self._move(chev)
        self.assertEqual(self.fly._type_fx.hover.target, 1.0)
        self._press(chev)
        self._release(chev)
        self.assertTrue(self.fly.is_expanded)
        self.fly.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertEqual(self.fly._type_fx.hover.target, 0.0)

    def test_opening_the_list_rises_rows_with_the_card_and_never_dents(self):
        heights, folds = [], []
        self.fly.toggle_expanded()
        self._run(0.35, lambda: (heights.append(self.fly._anim_card_h),
                                 folds.append([type_skin.fold_amount(self.fly._expand_t, i) for i in range(3)])))
        self.assertGreater(len(set(round(h, 1) for h in heights)), 3)          # animou
        self.assertEqual(heights, sorted(heights))                              # só cresce
        self.assertAlmostEqual(heights[-1], self.fly._target_expanded_height(), places=3)
        mid = next(f for f in folds if 0.2 < f[0] < 0.8)
        self.assertGreater(mid[0], mid[2])                                      # uma depois da outra
        self.assertEqual(folds[-1], [1.0, 1.0, 1.0])

    def test_mute_strike_animates_and_ends(self):
        fx = self.fly._type_fx
        now = time.perf_counter()
        self.assertEqual(fx.strike(type_skin.MASTER_KEY, False, now, True), 0.0)
        fx.strike(type_skin.MASTER_KEY, True, now, True)
        mid = fx.strike(type_skin.MASTER_KEY, True, now + 0.1, True)
        self.assertGreater(mid, 0.0)
        self.assertLess(mid, 1.0)
        self.assertTrue(fx.busy(now + 0.1))
        self.assertAlmostEqual(fx.strike(type_skin.MASTER_KEY, True, now + 1.0, True), 1.0)
        self.assertFalse(fx.busy(now + 1.0))
        self.assertEqual(fx.strike("x", False, now, True), 0.0)
        self.assertEqual(fx.strike("x", True, now, False), 1.0)                 # sem animações: na hora

    def _paint_lines(self):
        """Os argumentos de cada linha pintada no próximo quadro (via _paint_line)."""
        calls = []
        real = type_skin._paint_line
        with mock.patch.object(type_skin, "_paint_line",
                               side_effect=lambda *a, **k: (calls.append((a, k)), real(*a, **k))):
            img = QImage(self.fly.width(), self.fly.height(), QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(0)
            p = QPainter(img)
            self.fly.render(p, QPoint(0, 0))
            p.end()
        return calls

    def test_mute_dissolves_volume_into_muted_together_with_the_strike(self):
        fx = self.fly._type_fx
        now = time.perf_counter()
        self.assertEqual(fx.master_word(False, now, True), 0.0)
        fx.master_word(True, now, True)
        fx.strike(type_skin.MASTER_KEY, True, now, True)   # o mesmo instante: juntos
        mid_word = fx.master_word(True, now + 0.15, True)
        self.assertGreater(mid_word, 0.0)
        self.assertLess(mid_word, 1.0)
        self.assertGreater(fx.strike(type_skin.MASTER_KEY, True, now + 0.15, True), 0.0)
        self.assertTrue(fx.busy(now + 0.35))                                     # o nome dura mais que o traço
        self.assertEqual(fx.master_word(True, now + type_skin.WORD_S + 0.01, True), 1.0)
        self.assertFalse(fx.busy(now + type_skin.WORD_S + 0.01))
        fx.master_word(False, now + 1.0, True)                                   # desmutar: o caminho de volta
        self.assertLess(fx.master_word(False, now + 1.1, True), 1.0)
        self.assertEqual(fx.master_word(False, now + 2.0, True), 0.0)
        self.assertEqual(fx.master_word(True, now + 2.0, False), 1.0)            # sem animações: na hora

    def test_opening_already_muted_shows_muted_without_animating(self):
        fx = type_skin.TypeFx()
        self.assertEqual(fx.master_word(True, time.perf_counter(), True), 1.0)
        self.assertFalse(fx.busy(time.perf_counter()))

    def test_paint_passes_the_word_only_to_the_master_line(self):
        self._expand()
        self.fly._type_fx = type_skin.TypeFx()
        self.fly.master_muted = True
        calls = self._paint_lines()
        master_args, master_kw = calls[0]
        self.assertEqual(master_args[1], "Volume")
        self.assertEqual(master_kw["alt_label"], type_skin.master_label(True))
        self.assertEqual(master_kw["swap"], 1.0)                                 # nasceu mudo: já "Mutado"
        self.assertTrue(all("alt_label" not in kw for _, kw in calls[1:]))       # os apps guardam o nome

    def test_paint_closes_its_painter_at_the_end_of_the_frame(self):
        # Quem guarda o painter (aqui, o espião do _paint_line) não pode segurar um painter ativo: destruído pelo
        # coletor depois da imagem do render(), ele abortava o processo testes depois.
        calls = self._paint_lines()
        self.assertTrue(calls)
        self.assertFalse(calls[0][0][0].isActive())

    def test_the_muted_word_keeps_the_label_clickable(self):
        self.fly.on_master_volume_changed(50, True)
        card = self.fly._card_rect()
        rect = type_skin.master_label_rect(self.fly, card)
        lf = type_skin.label_font(True)
        widest = max(lf.width(type_skin.master_label(False)), lf.width(type_skin.master_label(True)))
        self.assertGreaterEqual(rect.width(), widest)
        self._press(self._master_label())
        self._release(self._master_label())
        self.assertEqual(self.mutes, [1])

    def test_the_word_dissolve_paints_both_words_mid_way(self):
        p = mock.Mock()
        p.opacity.return_value = 1.0
        f = type_skin.label_font(True)
        drawn = []
        with mock.patch.object(type(f), "draw", lambda self, painter, text, x, y: drawn.append((text, y))):
            type_skin._paint_line(p, "Volume", f, 50, type_skin.master_font(), 0.0, 200.0, 0.0, 58.8,
                                  QColor("#fff"), QColor("#888"), QColor("#fa3"), 0.5, 0.0,
                                  alt_label="Mutado", swap=0.5)
        words = [d for d in drawn if d[0] in ("Volume", "Mutado")]
        self.assertEqual([w for w, _ in words], ["Volume", "Mutado"])
        self.assertEqual(words[0][1], words[1][1])                                # a mesma linha de base
        opacities = [c.args[0] for c in p.setOpacity.call_args_list]
        self.assertIn(0.5, opacities)

    def test_switching_from_fluent_animates_the_height_and_ends_clean(self):
        self.fly._apply_theme_now(DEFAULT_THEME)
        self.fly.show()
        QApplication.processEvents()
        self.fly._apply_theme(MIN)
        tx = self.fly._skin_tx
        self.assertIsNotNone(tx)
        t0 = tx._t0
        heights = []
        for frac in (0.0, 0.15, 0.3, 0.5, 0.75, 1.0):   # relógio da troca controlado: não depende da carga da máquina
            tx._clock = lambda f=frac: t0 + f * mf.SKIN_SWITCH_MS / 1000.0
            self.fly._on_tick()
            heights.append(self.fly._anim_card_h)
        self.assertEqual(heights[0], 50.0)                                     # parte da altura antiga
        self.assertTrue(any(55.0 < h < 95.0 for h in heights))                 # passou pelo meio
        self.fly._glide.stop(settle=True)
        self.fly._on_tick()                                                    # a troca acaba no quadro seguinte
        self.assertIsNone(self.fly._skin_tx)
        self.assertEqual(self.fly._anim_card_h, type_skin.METRICS["COLLAPSED_H"])

    def test_without_windows_animations_it_switches_at_once(self):
        self.fly._apply_theme_now(DEFAULT_THEME)
        with mock.patch.object(mf, "animations_enabled", return_value=False):
            self.fly._apply_theme(MIN)
        self.assertIsNone(self.fly._skin_tx)
        self.assertEqual(self.fly._anim_card_h, type_skin.METRICS["COLLAPSED_H"])

    def test_it_paints_the_number_and_dims_it_when_low(self):
        def ink_at_number(volume):
            self.fly.master_muted = False
            self.fly.master_slider.value = volume   # na hora, sem o deslize
            img = QImage(self.fly.width(), self.fly.height(), QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(0)
            p = QPainter(img)
            self.fly.render(p, QPoint(0, 0))
            p.end()
            card = self.fly._card_rect()
            best = 0
            for x in range(int(card.right() - 90), int(card.right() - 20)):
                for y in range(int(card.top() + 20), int(card.top() + 70)):
                    best = max(best, img.pixelColor(x, y).lightness())
            return best
        self.assertGreater(ink_at_number(100), ink_at_number(5) + 40)


if __name__ == "__main__":
    unittest.main()
