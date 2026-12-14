"""Modal "Novidades": quando aparece, textos completos, entrada/saída animadas, palcos que só tocam à vista, troca de
vista na mola, raio cheio e o caso sem animações."""

import types
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from app.core.i18n import TRANSLATIONS
from app.hub import whats_new_notes as notes
from app.hub.components import whats_new_modal as wm
from app.hub.components import whats_new_stages as ws
from app.hub.theme import THEME_DARK, THEME_LIGHT

_app = QApplication.instance() or QApplication([])

FRAME = 1.0 / 60.0


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class _Config:
    def __init__(self, seen=None, fresh=False):
        self.data = {} if seen is None else {notes.SEEN_KEY: seen}
        self.fresh_install = fresh

    def get_whats_new_seen(self):
        return self.data.get(notes.SEEN_KEY)

    def set_whats_new_seen(self, key):
        self.data[notes.SEEN_KEY] = key


# --- quando aparece ---------------------------------------------------------------------------------------------


class GatingTests(unittest.TestCase):
    def test_release_key_keeps_major_minor(self):
        self.assertEqual(notes.release_key("1.4.2"), "1.4")
        self.assertEqual(notes.release_key("1.4"), "1.4")

    def test_first_install_never_shows(self):
        self.assertIsNone(notes.pending_release(None, True, version="1.4.0"))

    def test_update_shows_once(self):
        self.assertIsNotNone(notes.pending_release(None, False, version="1.4.0"))
        self.assertIsNotNone(notes.pending_release("1.3", False, version="1.4.1"))
        self.assertIsNone(notes.pending_release("1.4", False, version="1.4.3"))

    def test_version_without_notes_shows_nothing(self):
        self.assertIsNone(notes.pending_release("1.2", False, version="1.3.0"))

    def test_forced_always_shows_latest(self):
        self.assertIs(notes.pending_release("9.9", True, version="1.0.0", forced=True), notes.latest_release())

    def test_take_pending_marks_seen(self):
        with patch.object(notes, "__version__", "1.4.0"), patch.dict("os.environ", {notes.FORCE_ENV: ""}):
            cfg = _Config(seen="1.3")
            self.assertIsNotNone(notes.take_pending(cfg))
            self.assertEqual(cfg.data[notes.SEEN_KEY], "1.4")
            self.assertIsNone(notes.take_pending(cfg))      # segunda abertura: nada

    def test_take_pending_first_install_records_current(self):
        with patch.object(notes, "__version__", "1.4.0"), patch.dict("os.environ", {notes.FORCE_ENV: ""}):
            cfg = _Config(fresh=True)
            self.assertIsNone(notes.take_pending(cfg))
            self.assertEqual(cfg.data[notes.SEEN_KEY], "1.4")


class TextTests(unittest.TestCase):
    def test_every_release_key_is_translated(self):
        keys = {"wn_title", "wn_version", "wn_continue", "wn_all_changes", "wn_back", "wn_all_title", "wn_also",
                "wn_close", "wn_open_btn", "wn_tips_count", "wn_stage_weather", "wn_stage_performance",
                "wn_stage_mixer"}
        for rel in notes.RELEASES:
            keys.add(rel.date_key)
            for h in rel.highlights:
                keys |= {h.title_key, h.body_key}
            for e in rel.extras:
                keys |= {e.title_key, e.body_key}
            for group_key, items in rel.changelog:
                keys.add(group_key)
                keys |= set(items)
        for lang in ("pt", "en"):
            missing = sorted(k for k in keys if not TRANSLATIONS[lang].get(k))
            self.assertEqual(missing, [], lang)


# --- o modal ----------------------------------------------------------------------------------------------------


class ModalTests(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock()
        fake = types.SimpleNamespace(perf_counter=self.clock)
        self._patches = [patch.object(wm, "time", fake), patch.object(ws, "time", fake)]
        for p in self._patches:
            p.start()
        self.host = QWidget()
        self.host.resize(1000, 720)
        self.host.show()

    def tearDown(self):
        for m in self.host.findChildren(wm.WhatsNewModal):
            with patch.object(wm, "animations_enabled", return_value=False):
                m._timer.stop()
                m.hide()
        self.host.close()
        self.host.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        for p in self._patches:
            p.stop()

    def _modal(self, animated=True, theme=THEME_DARK):
        with patch.object(wm, "animations_enabled", return_value=animated):
            return wm.WhatsNewModal(self.host, notes.latest_release(), theme)

    def _run(self, m, seconds):
        out = []
        for _ in range(int(round(seconds / FRAME))):
            self.clock.now += FRAME
            if not m._timer.isActive():
                break
            m._tick()
            out.append(m._progress)
        return out

    def test_open_animates_without_jumps(self):
        m = self._modal()
        m.open_animated()
        self.assertEqual(m._progress, 0.0)
        self.assertTrue(m.is_animating())
        seq = self._run(m, 0.5)
        self.assertAlmostEqual(seq[-1], 1.0)
        self.assertTrue(any(0.05 < v < 0.95 for v in seq))
        for a, b in zip(seq, seq[1:]):
            self.assertGreaterEqual(b, a - 1e-9)
            self.assertLess(b - a, 0.2)

    def test_close_animates_and_ends_clean(self):
        m = self._modal()
        m.open_animated()
        self._run(m, 0.5)
        got = []
        m.closed.connect(lambda: got.append(1))
        m.dismiss()
        seq = self._run(m, 0.4)
        self.assertTrue(any(0.05 < v < 0.95 for v in seq))
        self.assertEqual(got, [1])
        self.assertFalse(m.isVisible())
        self.assertFalse(m._timer.isActive())
        self.assertTrue(all(not s.live for s in m.stages))

    def test_escape_closes(self):
        m = self._modal(animated=False)
        m.open_animated()
        m.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
        self.assertFalse(m.isVisible())

    def test_stages_play_only_while_visible(self):
        m = self._modal()
        m.open_animated()
        self._run(m, 0.6)
        skins, mural = m.stages
        self.assertTrue(skins.live)
        c0 = skins.clock
        m.scroll_by(10000)
        self._run(m, 1.5)
        self.assertFalse(skins.live)       # rolou para fora: para
        c1 = skins.clock
        self._run(m, 1.0)
        self.assertEqual(skins.clock, c1)
        self.assertGreater(c1, c0)
        self.assertTrue(mural.live)

    def test_mural_populates_one_by_one(self):
        m = self._modal()
        m.open_animated()
        m.scroll_by(330)
        mural = m.stages[1]
        counts = []
        for _ in range(int(5.0 / FRAME)):
            self.clock.now += FRAME
            m._tick()
            counts.append(mural.count.value)
        steps = [c for a, c in zip(counts, counts[1:]) if c != a]
        self.assertEqual(steps[0], 1)
        self.assertEqual(max(counts), len(mural.balloons))
        self.assertTrue(all(b - a == 1 for a, b in zip(steps, steps[1:]) if b > a))

    def test_view_slides_and_timer_rests_on_changelog(self):
        m = self._modal()
        m.open_animated()
        self._run(m, 0.6)
        m.show_all_changes()
        pos = []
        for _ in range(int(1.5 / FRAME)):
            self.clock.now += FRAME
            if not m._timer.isActive():
                break
            m._tick()
            pos.append(m.view_position())
        self.assertTrue(any(0.05 < v < 0.95 for v in pos))
        self.assertAlmostEqual(m.view_position(), 1.0)
        self.assertTrue(all(not s.live for s in m.stages))
        self.assertFalse(m._timer.isActive())     # nada tocando: zero quadros
        m.show_highlights()
        self.assertTrue(m._timer.isActive())

    def test_without_animations_everything_is_instant(self):
        m = self._modal(animated=False)
        m.open_animated()
        self.assertEqual(m._progress, 1.0)
        self.assertFalse(m.is_animating())
        mural = m.stages[1]
        self.assertEqual(mural.count.value, len(mural.balloons))
        m.show_all_changes()
        self.assertEqual(m.view_position(), 1.0)
        got = []
        m.closed.connect(lambda: got.append(1))
        m.dismiss()
        self.assertEqual(got, [1])
        self.assertFalse(m.isVisible())

    def test_paints_in_every_theme(self):
        for theme in (THEME_DARK, THEME_LIGHT):
            m = self._modal(theme=theme)
            m.open_animated()
            self._run(m, 0.6)
            img = self.host.grab().toImage()
            card = m.card_rect()
            inside = img.pixelColor(int(card.center().x()), int(card.top() + 6))
            outside = img.pixelColor(4, 4)
            self.assertNotEqual(inside.name(), outside.name())   # cartão sobre o fundo escurecido
            m._timer.stop()
            m.hide()

    def test_mural_counter_never_leaks_outside_viewport_or_card_when_scrolled_up(self):
        """Regressão: _paint_count não pode desligar/substituir o clip do modal e vazar para fora ao rolar p/ cima."""
        m = self._modal(animated=False, theme=THEME_DARK)
        m.open_animated()
        m._views[0].scroll.snap(0.0)
        m._views[0].scroll.t = 0.0
        vp = m._viewport(0)
        img_with = m.grab().toImage()
        orig = m.stages[1]._paint_count
        m.stages[1]._paint_count = lambda p, r: None
        img_without = m.grab().toImage()
        m.stages[1]._paint_count = orig
        for y in range(int(vp.bottom()) + 1, img_with.height()):
            for x in range(img_with.width()):
                self.assertEqual(
                    img_with.pixel(x, y), img_without.pixel(x, y),
                    f"contador vazou abaixo do viewport em ({x}, {y}) (vp.bottom={vp.bottom():.1f})",
                )
        m.hide()

    def test_open_freezes_backdrop_with_opaque_paint_event(self):
        m = self._modal(animated=False, theme=THEME_DARK)
        m.open_animated()
        self.assertIsNotNone(m._backdrop)
        self.assertTrue(m.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent))
        m.hide()

    def test_scrollbar_linger_rests_frame_timer_on_changelog(self):
        m = self._modal(animated=True, theme=THEME_DARK)
        m.open_animated()
        self._run(m, 0.6)
        m.show_all_changes()
        self._run(m, 1.0)
        self.assertFalse(m._timer.isActive())
        m.scroll_by(20.0)
        m._views[1].scroll.snap(m._views[1].scroll.t)   # isola a espera de THUMB_LINGER_S após o scroll assentar
        # Após o fade-in da barrinha (0,2 s), durante os 0,8 s de espera o FrameTimer deve ficar parado
        self._run(m, 0.30)
        self.assertFalse(m._timer.isActive())
        self.assertTrue(m._thumb_timer.isActive())
        m._thumb_timer.stop()
        m.hide()

    def test_stage_only_dirty_rect_skips_chrome_repaint(self):
        m = self._modal(animated=True, theme=THEME_DARK)
        m.open_animated()
        self._run(m, 0.8)
        m.scroll_by(330.0)
        self._run(m, 1.5)
        # Dispara um repaint estritamente no retângulo do mural dentro do viewport
        vp0 = m._viewport(0).adjusted(1.0, 0.0, -1.0, 0.0).toAlignedRect()
        dirty = m.stage_rects()[1].intersected(m._viewport(0)).toAlignedRect().intersected(vp0)
        self.assertFalse(dirty.isEmpty())
        with patch.object(m, "_paint_chrome", side_effect=AssertionError("repintou chrome à toa")):
            m.repaint(dirty)
        m._timer.stop()
        m.hide()

    def test_scroll_spring_never_overshoots_target(self):
        """A rolagem do modal é criticamente amortecida: nunca passa do alvo nem volta para trás."""
        m = self._modal(animated=True, theme=THEME_DARK)
        m.open_animated()
        self._run(m, 0.8)
        m.scroll_by(240.0)
        target = m._views[0].scroll.t
        self.assertGreater(target, 0.0)
        peak = 0.0
        for _ in range(90):
            self.clock.now += FRAME
            m._tick()
            peak = max(peak, m.scroll_offset(0))
        self.assertLessEqual(peak, target + 1e-6)
        m._timer.stop()
        m.hide()


class HubWiringTests(unittest.TestCase):
    """O Hub abre o modal uma vez depois de uma atualização, o botão "Novidades" reabre, e o tema acompanha."""

    def setUp(self):
        from app.hub import hub_window as hw

        self.hw = hw
        with patch.object(hw.QTimer, "singleShot"):    # sem a consulta ao GitHub de 5 s depois
            self.win = hw.AimedgetHubWindow()

    def tearDown(self):
        m = self.win._whats_new
        if m is not None:
            with patch.object(wm, "animations_enabled", return_value=False):
                m._timer.stop()
        self.win.tray_icon.hide()
        self.win.hide()
        self.win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_first_show_after_update_schedules_the_modal_once(self):
        rel = notes.latest_release()
        with patch.object(notes, "take_pending", return_value=rel) as take, \
                patch.object(self.hw.QTimer, "singleShot") as later:
            self.win.show()
            self.win.hide()
            self.win.show()
        take.assert_called_once()
        delays = [c.args[0] for c in later.call_args_list if c.args and c.args[0] == self.hw.WHATS_NEW_DELAY_MS]
        self.assertEqual(len(delays), 1)

    def test_nothing_pending_schedules_nothing(self):
        with patch.object(notes, "take_pending", return_value=None), \
                patch.object(self.hw.QTimer, "singleShot") as later:
            self.win.show()
        self.assertFalse(any(c.args and c.args[0] == self.hw.WHATS_NEW_DELAY_MS for c in later.call_args_list))

    def test_open_button_and_theme(self):
        with patch.object(wm, "animations_enabled", return_value=False):
            self.win.show()
            self.win.open_whats_new()
            first = self.win._whats_new
            self.assertIsNotNone(first)
            self.assertTrue(first.is_open())
            self.win.open_whats_new()                  # já aberto: não empilha outro
            self.assertIs(self.win._whats_new, first)
            self.win._apply_theme(THEME_LIGHT)
            self.assertIs(first._theme, THEME_LIGHT)
            first.dismiss()
        self.assertIsNone(self.win._whats_new)


class IconTests(unittest.TestCase):
    def test_bolt_is_filled(self):
        img = QImage(48, 48, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        wm.paint_icon(p, "bolt", QRectF(0, 0, 48, 48), QColor("#ffffff"), QColor("#ff9900"))
        p.end()
        # (9, 12) no viewBox fica longe do contorno: só tem tinta se o raio for cheio
        self.assertGreater(img.pixelColor(18, 24).alpha(), 240)

    def test_phone_is_filled_with_a_hollow_button(self):
        img = QImage(48, 48, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        wm.paint_icon(p, "phone", QRectF(0, 0, 48, 48), QColor("#ffffff"), QColor("#ff9900"), hole=QColor("#000000"))
        p.end()
        self.assertEqual(img.pixelColor(24, 20).name(), "#ffffff")   # meio da tela: cheio
        self.assertLess(img.pixelColor(24, 36).lightness(), 40)       # botão: na cor do quadradinho


class MixerDemoTests(unittest.TestCase):
    def _shot(self, demo, now):
        img = QImage(240, 220, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        demo.paint(p, QRectF(0, 0, *demo.shape), now, THEME_DARK)
        p.end()
        return img

    def test_three_skins_make_a_carousel_and_the_mixer_waits_its_turn(self):
        st = ws.SkinsStage(THEME_DARK, animated=True)
        self.assertTrue(st.carousel)
        mixer = st.demos[2]
        self.assertIsInstance(mixer, ws.MixerDemo)
        self.assertTrue(mixer.parked)
        st.set_live(True)
        t = 0.0
        while t < ws.CAROUSEL_S * 2 + 0.1:      # weather → perf → mixer
            t += FRAME
            st.advance(t)
        self.assertFalse(mixer.parked)
        self.assertAlmostEqual(mixer.t0, ws.CAROUSEL_S * 2, delta=FRAME * 2)

    def test_script_scrubs_then_mutes_and_ends_clean(self):
        d = ws.MixerDemo(animated=True)
        d.on_front(0.0)
        seen, muted_at = set(), None
        t = 0.0
        while t < ws.MIX_LEAVE[1] + 0.6:
            t += FRAME
            d.tick(t)
            self._shot(d, t)
            seen.add(d.value)
            if d.muted and muted_at is None:
                muted_at = t
        self.assertIn(40, seen)
        self.assertIn(72, seen)
        self.assertGreater(len(seen), 10)                     # o número anda, não pula
        self.assertAlmostEqual(muted_at, ws.MIX_MUTE_AT, delta=FRAME * 2)
        mid = d.fx.strike("__master__", True, ws.MIX_MUTE_AT + 0.1, True)
        self.assertGreater(mid, 0.0)
        self.assertFalse(d.muted)
        self.assertIsNone(d.cursor)
        self.assertFalse(d.fx.busy(t))
        self.assertIsNone(d.frame_interval(t, 1.0))           # depois do roteiro: sem quadros

    def test_without_animations_is_still(self):
        d = ws.MixerDemo(animated=False)
        d.tick(2.0)
        self.assertIsNone(d.cursor)
        self.assertIsNone(d.frame_interval(2.0, 1.0))
        self.assertTrue(d.apps[1][2])                          # um app mudo mostra o traço no quadro final


if __name__ == "__main__":
    unittest.main()
