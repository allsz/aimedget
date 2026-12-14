"""
Formato livre do cartão do Music (Vinil, Capa Completa, Ecos): o canto e o "Igualar tamanho" mudam largura e altura
sem mexer no tamanho do texto; cada skin re-arranja as peças por faixa, com movimento. Protótipo:
mockups/music-free-resize.html.
"""

import time
import unittest
from unittest import mock

from PySide6.QtCore import QBuffer, QIODevice, QEvent, QObject, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QImage, QMouseEvent, QPixmap
from PySide6.QtWidgets import QApplication

from app.core.config_manager import config_manager
from app.widgets.music.skins import free_layout as fl
from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.ripple_skin import RippleSkin
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin

_app = QApplication.instance() or QApplication([])
FREE = (VinylMusicSkin, FullCoverSkin, RippleSkin)
ANIM = "app.widgets.music.skins.base_skin.animations_enabled"


def _render(skin):
    pm = QPixmap(skin.size())
    pm.fill(Qt.GlobalColor.transparent)
    skin.render(pm)


def _mouse(skin, kind, local: QPointF, global_pos: QPointF, buttons=Qt.MouseButton.LeftButton):
    ev = QMouseEvent(kind, local, global_pos, Qt.MouseButton.LeftButton, buttons, Qt.KeyboardModifier.NoModifier)
    {QEvent.Type.MouseButtonPress: skin.mousePressEvent, QEvent.Type.MouseMove: skin.mouseMoveEvent,
     QEvent.Type.MouseButtonRelease: skin.mouseReleaseEvent}[kind](ev)


SHAPE_KEYS = ("card_shape", "card_shape_vinyl", "card_shape_fullcover", "card_shape_ripple", "card_shape_stacked")


def _clear_shapes():
    for key in SHAPE_KEYS:
        config_manager.set_music_card_shape(None, key)
    config_manager.set_music_group_side(None)


class FreeShapeBase(unittest.TestCase):
    def setUp(self):
        _clear_shapes()

    def tearDown(self):
        _clear_shapes()


class DefaultShapeKeepsTheOldLayout(FreeShapeBase):
    """No 16:9 de sempre as peças ficam exatamente onde estavam (cliques e desenho)."""

    def test_cover_skins_hitboxes_match_the_fixed_layout(self):
        for cls in (RippleSkin, FullCoverSkin):
            with self.subTest(skin=cls.__name__):
                skin = cls(scale=0.5)
                s = 0.5
                r = 54 if cls is RippleSkin else 49
                cy = 480 if cls is RippleSkin else 448
                self.assertEqual(skin.card_shape(), (960.0, 540.0))
                self.assertAlmostEqual(skin.rect_main.x(), (842 - r) * s, places=3)
                self.assertAlmostEqual(skin.rect_main.y(), (256 - r) * s, places=3)
                self.assertEqual(skin.rect_prev, QRectF(42 * s, (cy - 28) * s, 56 * s, 56 * s))
                self.assertEqual(skin.rect_next, QRectF(648 * s, (cy - 28) * s, 56 * s, 56 * s))
                self.assertEqual(skin.rect_shuffle, QRectF(738 * s, (cy - 28) * s, 56 * s, 56 * s))
                self.assertEqual(skin.rect_repeat, QRectF(828 * s, (cy - 28) * s, 56 * s, 56 * s))
                self.assertEqual(skin.rect_bar_hit, QRectF(132 * s, (cy - 24) * s, 486 * s, 48 * s))
                skin.close()

    def test_vinyl_hitboxes_and_disc_match_the_fixed_layout(self):
        skin = VinylMusicSkin(scale=0.5)
        s = 0.5
        self.assertEqual(skin.rect_main, QRectF(52 * s, 398 * s, 110 * s, 78 * s))
        self.assertEqual(skin.rect_prev, QRectF(178 * s, 398 * s, 110 * s, 78 * s))
        self.assertEqual(skin.rect_next, QRectF(304 * s, 398 * s, 110 * s, 78 * s))
        self.assertEqual(skin.rect_bar_hit, QRectF(52 * s, 310 * s, 405 * s, 36 * s))
        cx, cy, k = skin._disc_at
        self.assertAlmostEqual(cx, 690.0, places=3)
        self.assertAlmostEqual(cy, 270.0, places=3)
        self.assertAlmostEqual(k, 1.0, places=4)
        skin.close()

    def test_default_layout_values(self):
        lay = fl.cover_layout(960, 540, "ripple")
        self.assertEqual((lay["title"].y, lay["artist"].y, lay["title"].w), (359.0, 399.0, 690.0))
        lay = fl.cover_layout(960, 540, "fullcover")
        # texto logo acima da barra (y 448), como no Ecos; a largura continua a de sempre
        self.assertEqual((lay["title"].y, lay["artist"].y, lay["bar"].y, lay["title"].w), (320.0, 365.0, 448.0, 690.0))
        self.assertLess(lay["bar"].y - lay["title"].y, 140.0)
        lay = fl.vinyl_layout(960, 540)
        self.assertEqual((lay["title"].y, lay["artist"].y, lay["bar"].y), (213.0, 265.0, 326.0))
        self.assertAlmostEqual(lay["title"].w, 405.0, places=3)


class Tiers(FreeShapeBase):
    def test_cover_tiers_follow_the_shape(self):
        self.assertEqual(fl.cover_layout(960, 540, "ripple").tier, "roomy")
        self.assertEqual(fl.cover_layout(960, 360, "ripple").tier, "regular")
        lay = fl.cover_layout(480, 240, "fullcover")
        self.assertEqual(lay.tier, "compact narrow")
        self.assertFalse(lay["shuffle"].show)
        self.assertFalse(lay["repeat"].show)
        self.assertFalse(lay["logo"].show)

    def test_the_bar_shrinks_before_shuffle_and_repeat_leave(self):
        """Estreito: o espaço entre os ícones aperta e a barra encolhe; os extras só saem com a barra no mínimo."""
        lay = fl.cover_layout(640, 540, "ripple")
        self.assertTrue(lay["shuffle"].show and lay["repeat"].show)
        self.assertGreaterEqual(lay["bar"].w, fl.BAR_MIN)
        self.assertLess(lay["bar"].w, 478.0)
        self.assertLess(lay["repeat"].x - lay["shuffle"].x, 90.0)   # vão apertado
        self.assertLessEqual(lay["repeat"].x, 640 - lay.vals["pad"] - 48.0)
        lay = fl.cover_layout(500, 540, "ripple")
        self.assertFalse(lay["shuffle"].show)
        self.assertGreaterEqual(lay["bar"].w, fl.BAR_MIN)

    def test_unsupported_shuffle_and_repeat_give_their_room_to_the_bar(self):
        full = fl.cover_layout(960, 540, "fullcover")
        lay = fl.cover_layout(960, 540, "fullcover", shuffle=False, repeat=False)
        self.assertFalse(lay["shuffle"].show or lay["repeat"].show)
        self.assertEqual(lay.tier, "roomy")
        self.assertGreater(lay["bar"].w, full["bar"].w)
        self.assertEqual(lay["next"].x, 960 - 56 - 14.0)
        only_repeat = fl.cover_layout(960, 540, "fullcover", shuffle=False)
        self.assertTrue(only_repeat["repeat"].show)
        self.assertEqual(only_repeat["repeat"].x, full["repeat"].x)
        self.assertEqual(only_repeat["next"].x, full["shuffle"].x)

    def test_vinyl_centers_the_buttons_when_close_to_square(self):
        lay = fl.vinyl_layout(760, 700)
        self.assertEqual(lay.tier, "stacked")
        left = lay["main"].x - lay["title"].x
        right = (lay["title"].x + lay["title"].w) - (lay["next"].x + lay["next"].w)
        self.assertGreater(left, 1.0)
        self.assertAlmostEqual(left, right, places=3)
        self.assertEqual(fl.vinyl_layout(960, 540)["main"].x, 52.0)   # 16:9 segue alinhado à esquerda

    def test_everything_stays_inside_the_card(self):
        for W, H in ((480, 220), (2400, 220), (480, 1600), (700, 400), (1400, 900)):
            for skin in ("ripple", "fullcover"):
                lay = fl.cover_layout(W, H, skin)
                for key, b in lay.boxes.items():
                    if b.show:
                        with self.subTest(shape=(W, H), skin=skin, key=key):
                            self.assertGreaterEqual(b.x, 0.0)
                            self.assertLessEqual(b.x + (b.w if key in ("bar", "title", "artist") else 0), W)
                            self.assertGreater(b.y, 0.0)
                            self.assertLess(b.y, H)
            w, h = fl.vinyl_fit_shape(W, H)
            lay = fl.vinyl_layout(w, h)
            for key in ("title", "artist", "bar", "main"):
                b = lay[key]
                with self.subTest(shape=(w, h), vinyl=key):
                    self.assertGreaterEqual(b.x, 0.0)
                    self.assertLessEqual(b.x + b.w, w + 0.01)
                    self.assertGreater(b.y, 0.0)
                    self.assertLess(b.y + (b.h if key == "main" else 0), h + 0.01)
            cx, cy, k = lay["disc"].x, lay["disc"].y, lay["disc"].w
            with self.subTest(shape=(w, h), vinyl="disc"):
                self.assertGreaterEqual(cy - 210 * k, 0.0)
                self.assertLessEqual(cy + 210 * k, h)
                self.assertLessEqual(cx + 231 * k, w)   # base do braço inclusive

    def test_vinyl_puts_the_disc_on_top_when_tall_and_widens_when_too_narrow(self):
        self.assertEqual(fl.vinyl_layout(600, 800).tier, "stacked")
        lay = fl.vinyl_layout(600, 800)
        self.assertLess(lay["disc"].y, lay["title"].y)
        w, h = fl.vinyl_fit_shape(480, 400)   # baixo e estreito demais: não há layout, o Vinil alarga
        self.assertEqual(h, 400)
        self.assertGreaterEqual(w, fl.vinyl_min_width(400))
        self.assertGreaterEqual(fl.vinyl_layout(w, h)["title"].w, fl.VINYL_COL_MIN - 0.01)
        self.assertEqual(fl.vinyl_layout(1300, 260).tier, "compact")


class GripResize(FreeShapeBase):
    def test_corner_changes_width_and_height_independently_without_touching_the_scale(self):
        for cls in FREE:
            with self.subTest(skin=cls.__name__):
                _clear_shapes()
                skin = cls(scale=0.5)
                grip = skin.get_resize_grip_rect().center()
                g0 = QPointF(1000, 1000)
                with mock.patch.object(skin, "_neighbor_card_sizes", return_value=[]):
                    _mouse(skin, QEvent.Type.MouseButtonPress, grip, g0)
                    self.assertTrue(skin._is_resizing)
                    _mouse(skin, QEvent.Type.MouseMove, grip, g0 + QPointF(60, -40))
                    _mouse(skin, QEvent.Type.MouseButtonRelease, grip, g0 + QPointF(60, -40), Qt.MouseButton.NoButton)
                self.assertAlmostEqual(skin.scale, 0.5)
                w, h = skin.card_shape()
                self.assertAlmostEqual(w, 960 + 120, places=3)
                self.assertAlmostEqual(h, 540 - 80, places=3)
                self.assertEqual(skin.width(), skin._window_size()[0])
                self.assertEqual(config_manager.get_music_card_shape(cls.SHAPE_KEY), (w, h))   # gravado ao soltar
                skin.close()

    def test_corner_snaps_to_a_neighbor_width_and_to_16_9(self):
        skin = RippleSkin(scale=0.5)
        with mock.patch.object(skin, "_neighbor_card_sizes", return_value=[(300.0, 150.0)]):
            w, h = skin._snapped_shape(305.0, 230.0)
            self.assertEqual(w, 300.0)
            w, h = skin._snapped_shape(250.0, 146.0)
            self.assertEqual(h, 150.0)
        with mock.patch.object(skin, "_neighbor_card_sizes", return_value=[]):
            w, h = skin._snapped_shape(400.0, 228.0)
            self.assertAlmostEqual(h, 225.0)   # 16:9
        skin.close()

    def test_stacked_cover_resizes_freely_with_its_own_saved_shape(self):
        config_manager.set_music_card_shape(None, "card_shape_stacked")
        skin = CapaEmpilhadaSkin(scale=0.5)
        self.assertEqual(skin.card_shape(), (980.0, 480.0))
        grip = skin.get_resize_grip_rect().center()
        g0 = QPointF(1000, 1000)
        with mock.patch.object(skin, "_neighbor_card_sizes", return_value=[]):
            _mouse(skin, QEvent.Type.MouseButtonPress, grip, g0)
            _mouse(skin, QEvent.Type.MouseMove, grip, g0 + QPointF(-190, 60))
            _mouse(skin, QEvent.Type.MouseButtonRelease, grip, g0 + QPointF(-190, 60), Qt.MouseButton.NoButton)
        self.assertEqual(skin.card_shape(), (600.0, 600.0))
        self.assertAlmostEqual(skin.scale, 0.5)
        self.assertEqual(config_manager.get_music_card_shape("card_shape_stacked"), (600.0, 600.0))
        for key in SHAPE_KEYS[:-1]:
            self.assertIsNone(config_manager.get_music_card_shape(key))   # o formato das outras skins não muda
        skin.close()
        config_manager.set_music_card_shape(None, "card_shape_stacked")


class MatchSize(FreeShapeBase):
    def test_match_changes_only_the_asked_side_and_keeps_text_size(self):
        skin = FullCoverSkin(scale=0.5)
        skin.match_card_size(target_w=300.0)
        self.assertEqual(skin.card_shape(), (600.0, 540.0))
        self.assertAlmostEqual(skin.scale, 0.5)
        skin.match_card_size(target_h=200.0)
        self.assertEqual(skin.card_shape(), (600.0, 400.0))
        self.assertIsNone(config_manager.get_music_card_shape(FullCoverSkin.SHAPE_KEY))   # o lembrado não muda
        self.assertEqual(config_manager.get_music_group_side(), ("h", 200.0))            # o lado do grupo, sim
        skin.close()

    def test_match_animates_through_intermediate_shapes_and_ends_clean(self):
        skin = RippleSkin(scale=0.5)
        skin.show()
        _app.processEvents()
        with mock.patch(ANIM, return_value=True):
            skin.match_card_size(target_w=300.0, animate=True)
            self.assertTrue(skin.is_scale_animating())   # o alinhador da ancoragem espera
            self.assertEqual(skin.card_shape()[0], 960.0)   # não pulou
            widths = []
            end = time.perf_counter() + 10.0   # sai assim que a mola termina; folga para a suíte na tela
            while skin.is_shape_animating() and time.perf_counter() < end:
                _app.processEvents()
                widths.append(skin.card_shape()[0])
                time.sleep(0.004)
        self.assertFalse(skin.is_scale_animating())
        self.assertGreater(len(set(round(w) for w in widths)), 5)
        self.assertEqual(skin.card_shape(), (600.0, 540.0))
        self.assertGreaterEqual(min(widths), 600.0 - 0.5)   # sem passar do alvo
        self.assertEqual(skin.width(), skin._window_size()[0])
        skin.close()

    def test_without_animations_or_hidden_changes_at_once(self):
        skin = VinylMusicSkin(scale=0.5)
        skin.animate_shape_to(1200, 540)   # oculto
        self.assertFalse(skin.is_shape_animating())
        self.assertEqual(skin.card_shape(), (1200.0, 540.0))
        skin.show()
        with mock.patch(ANIM, return_value=False):
            skin.match_card_size(target_h=400.0, animate=True)
        self.assertFalse(skin.is_shape_animating())
        self.assertEqual(skin.card_shape(), (1200.0, 800.0))
        skin.close()

    def test_hiding_mid_animation_settles_on_the_target(self):
        skin = RippleSkin(scale=0.5)
        skin.show()
        with mock.patch(ANIM, return_value=True):
            skin.animate_shape_to(700, 300)
            skin.hide()
        self.assertFalse(skin.is_shape_animating())
        self.assertEqual(skin.card_shape(), (700.0, 300.0))
        skin.close()


class TierMotion(FreeShapeBase):
    def test_pieces_slide_and_fade_on_a_tier_change_and_end_clean(self):
        m = fl.LayoutMotion()
        t = 100.0
        m.frame(fl.cover_layout(960, 540, "ripple"), True, t)
        before = m.place("title")
        m.frame(fl.cover_layout(960, 260, "ripple"), True, t + 0.016)   # cai para compacto
        tgt = fl.cover_layout(960, 260, "ripple")["title"]
        first = m.place("title")
        self.assertTrue(m.busy())
        self.assertGreater(abs(first.y - tgt.y), 20.0)   # não pulou: saiu de perto de onde estava
        self.assertLess(abs(first.y - before.y), abs(tgt.y - before.y))
        logo_alpha = []
        ys = []
        for i in range(2, 120):
            m.frame(fl.cover_layout(960, 260, "ripple"), True, t + i * 0.016)
            ys.append(m.place("title").y)
            logo_alpha.append(m.place("logo").a)
            if not m.busy():
                break
        self.assertFalse(m.busy())
        self.assertEqual(m.place("title").y, tgt.y)
        self.assertEqual(m.place("logo").a, 0.0)   # o logo saiu (compacto) sumindo, não no corte
        self.assertTrue(any(0.05 < a < 0.95 for a in logo_alpha))
        self.assertGreater(len(set(round(y) for y in ys)), 5)

    def test_inside_a_tier_pieces_follow_the_shape_directly(self):
        m = fl.LayoutMotion()
        m.frame(fl.cover_layout(960, 540, "ripple"), True, 1.0)
        m.frame(fl.cover_layout(1000, 560, "ripple"), True, 1.016)   # mesma faixa: segue o canto sem atraso
        self.assertFalse(m.busy())
        self.assertEqual(m.place("bar").y, fl.cover_layout(1000, 560, "ripple")["bar"].y)

    def test_without_animations_tier_change_is_instant(self):
        m = fl.LayoutMotion()
        m.frame(fl.vinyl_layout(960, 540), False, 1.0)
        m.frame(fl.vinyl_layout(1300, 260), False, 1.016)
        self.assertFalse(m.busy())
        lay = fl.vinyl_layout(1300, 260)
        self.assertEqual(m.place("bar").x, lay["bar"].x)
        self.assertEqual(m.place("time_l").a, 0.0)

    def test_skins_paint_every_tier(self):
        for cls in FREE:
            skin = cls(scale=0.5)
            for shape in ((960, 540), (600, 800), (1300, 260), (480, 220), (700, 400)):
                with self.subTest(skin=cls.__name__, shape=shape):
                    skin.set_card_shape(*shape)
                    _render(skin)
            skin.close()


class TransportCaps(FreeShapeBase):
    """Botão que não faz nada é pior que nenhum: sem suporte do player, aleatório e repetir saem."""

    def test_worker_reads_the_player_capabilities(self):
        from types import SimpleNamespace
        from app.services.media_worker import transport_caps_of
        info = SimpleNamespace(controls=SimpleNamespace(is_shuffle_enabled=False, is_repeat_enabled=False))
        self.assertEqual(transport_caps_of(info), (False, False))
        info = SimpleNamespace(controls=SimpleNamespace(is_shuffle_enabled=True, is_repeat_enabled=False))
        self.assertEqual(transport_caps_of(info), (True, False))
        self.assertEqual(transport_caps_of(SimpleNamespace()), (True, True))   # sem informação: mantém

    def test_cover_skins_drop_the_buttons_and_their_click_areas(self):
        for cls in (RippleSkin, FullCoverSkin):
            with self.subTest(skin=cls.__name__):
                skin = cls(scale=0.5)
                bar_w = skin.rect_bar_hit.width()
                skin.set_transport_caps(False, False)
                self.assertTrue(skin.rect_shuffle.isEmpty() and skin.rect_repeat.isEmpty())
                cy = 480 if cls is RippleSkin else 448
                self.assertNotIn(skin._hit_test(QPointF(856 * 0.5, cy * 0.5)), ("shuffle", "repeat"))
                self.assertGreater(skin.rect_bar_hit.width(), bar_w)
                skin.set_transport_caps(True, True)
                self.assertFalse(skin.rect_shuffle.isEmpty())
                skin.close()

    def test_buttons_fade_out_instead_of_cutting(self):
        skin = RippleSkin(scale=0.5)
        skin.show()
        _app.processEvents()
        with mock.patch(ANIM, return_value=True), \
                mock.patch("app.widgets.music.skins.free_cover_mixin.animations_enabled", return_value=True):
            _render(skin)
            skin.set_transport_caps(False, False)
            alphas = []
            for _ in range(60):
                time.sleep(0.016)
                _render(skin)
                alphas.append(skin._pl("shuffle").a)
                if alphas[-1] == 0.0:
                    break
        self.assertTrue(any(0.05 < a < 0.95 for a in alphas))
        self.assertEqual(alphas[-1], 0.0)
        skin.close()

    def test_stacked_cover_hides_them_too(self):
        skin = CapaEmpilhadaSkin(scale=0.5)
        self.assertFalse(skin.rect_repeat.isEmpty())
        skin.set_transport_caps(False, True)   # oculto: na hora
        self.assertTrue(skin.rect_shuffle.isEmpty())
        self.assertFalse(skin.rect_repeat.isEmpty())
        self.assertEqual(skin.transport_alpha("shuffle"), 0.0)
        self.assertEqual(skin.transport_alpha("repeat"), 1.0)
        skin.close()


class SkinSwitchColors(FreeShapeBase):
    def test_a_skin_built_off_screen_takes_the_cover_without_the_idle_wave(self):
        """Trocar para o Vinil: a capa chega antes da janela aparecer; os botões já nascem na cor da capa."""
        cover = QImage(64, 64, QImage.Format.Format_ARGB32)
        cover.fill(0xFFD62828)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        cover.save(buf, "PNG")
        skin = VinylMusicSkin(scale=0.5)
        with mock.patch(ANIM, return_value=True):
            skin._update_and_cache_cover(bytes(buf.data()))
        self.assertFalse(skin._idle_trans_active)
        self.assertEqual(skin._idle_wave_state()[3], True)   # já mostra a capa (botões com a paleta dela)
        self.assertIs(skin.current_palette, skin.target_palette)
        skin.close()


class StackedCover(FreeShapeBase):
    """Capa Empilhada no formato livre (mockups/stacked-cover-free-resize.html)."""

    def setUp(self):
        super().setUp()
        config_manager.set_music_card_shape(None, "card_shape_stacked")

    def tearDown(self):
        config_manager.set_music_card_shape(None, "card_shape_stacked")
        super().tearDown()

    def test_default_shape_keeps_every_click_area(self):
        skin = CapaEmpilhadaSkin(scale=0.5)
        s, m = 0.5, float(skin.art_margin)
        R = lambda x, y, w, h: QRectF(m + x * s, m + y * s, w * s, h * s)
        self.assertEqual(skin.rect_main, R(518, 276, 120, 120))
        self.assertEqual(skin.rect_repeat, R(700 - 32, 336 - 32, 64, 64))
        self.assertEqual(skin.rect_shuffle, R(794 - 32, 336 - 32, 64, 64))
        self.assertEqual(skin.rect_bar_hit, R(86 - 10, 374 - 16, 304 + 20, 46))
        self.assertEqual(skin.rect_cover_drag, R(52, 54, 473 - 52, 372))
        lay = fl.stacked_layout(980, 480)
        self.assertEqual((lay["title"].x, lay["title"].y, lay["title"].w), (516.0, 148.0, 414.0))
        self.assertEqual(lay["sub"].y, 201.0)
        self.assertEqual(lay.vals["radius"], 88.0)
        skin.close()

    def test_layouts_by_shape(self):
        self.assertEqual(fl.stacked_layout(600, 600).tier, "stacked")
        lay = fl.stacked_layout(600, 600)
        self.assertLess(lay["stack"].y + 372 * lay["stack"].w, lay["title"].y)   # a pilha em cima do texto
        self.assertEqual(lay.vals["align"], "center")
        lay = fl.stacked_layout(1000, 240)
        self.assertEqual(lay.tier, "compact")
        self.assertLess(lay.vals["radius"], 88.0)   # cartão baixo não vira pílula
        self.assertLess(lay["play"].w, 120.0)
        lay = fl.stacked_layout(600, 480)
        self.assertTrue(lay["repeat"].show)
        self.assertFalse(lay["shuffle"].show)   # sem espaço: aleatório sai primeiro
        only_shuffle = fl.stacked_layout(980, 480, repeat=False)
        self.assertEqual(only_shuffle["shuffle"].x, 700.0)   # sobe para o lugar do repetir

    def test_stack_and_text_stay_inside_the_card(self):
        for W, H in ((480, 220), (2400, 220), (480, 1600), (600, 480), (1400, 900), (560, 800)):
            lay = fl.stacked_layout(W, H)
            st = lay["stack"]
            with self.subTest(shape=(W, H)):
                self.assertGreaterEqual(st.x, 0.0)
                self.assertGreaterEqual(st.y, 0.0)
                self.assertLessEqual(st.x + 421 * st.w, W + 0.01)
                self.assertLessEqual(st.y + 372 * st.w, H + 0.01)
                play = lay["play"]
                self.assertLessEqual(play.y + play.w, H)
                self.assertLessEqual(play.x + play.w, W)

    def test_stickers_follow_the_edge(self):
        from PySide6.QtGui import QPixmap as _Pm
        from app.core.theme_art import Sticker, fit_stickers_to_card
        pm = _Pm(4, 4)
        st = (Sticker(pm, anchor="bottom-left", x=159, y=-3, width=64, height=64),
              Sticker(pm, anchor="left", x=-10, y=4, width=64, height=64),
              Sticker(pm, anchor="top", x=8, y=2, width=76, height=76))
        self.assertIs(fit_stickers_to_card(st, 490, 240, 490, 240)[0], st[0])   # tamanho de sempre: as mesmas
        out = fit_stickers_to_card(st, 490, 240, 245, 240)
        self.assertAlmostEqual(out[0].x, 159 * 0.5)    # ao longo da borda de baixo: acompanha a largura
        self.assertEqual(out[0].y, -3)                 # para fora da borda: igual
        self.assertEqual(out[1].x, -10)
        self.assertAlmostEqual(out[1].y, 4.0)          # borda esquerda com a mesma altura
        self.assertAlmostEqual(out[2].x, 8 * 0.5)
        self.assertLess(out[0].width, 64)              # cartão menor: encolhem um pouco
        self.assertGreaterEqual(out[0].width, 64 * 0.72)
        self.assertEqual(out[0].width, out[0].height)  # nada estica

    def test_layout_change_slides_and_paints(self):
        skin = CapaEmpilhadaSkin(scale=0.5)
        for shape in ((980, 480), (600, 600), (1000, 240), (560, 800), (480, 220)):
            with self.subTest(shape=shape):
                skin.set_card_shape(*shape)
                _render(skin)
                self.assertEqual(skin.anchor_card_radius(), fl.stacked_card_radius(*shape) * 0.5)
        skin.close()
        m = fl.LayoutMotion()
        m.frame(fl.stacked_layout(980, 480), True, 1.0)
        m.frame(fl.stacked_layout(600, 600), True, 1.016)
        self.assertTrue(m.busy())
        self.assertGreater(abs(m.place("title").x - fl.stacked_layout(600, 600)["title"].x), 20.0)


class Persistence(FreeShapeBase):
    def test_new_skins_open_with_the_saved_shape_and_thumbnails_stay_16_9(self):
        config_manager.set_music_card_shape((700.0, 420.0))
        skin = FullCoverSkin(scale=0.5)
        self.assertEqual(skin.card_shape(), (700.0, 420.0))
        skin.close()
        vinyl = VinylMusicSkin(scale=0.5)
        self.assertEqual(vinyl.card_shape(), fl.vinyl_fit_shape(700.0, 420.0))
        vinyl.close()
        from app.widgets.music.skins import specs
        specs._cached_instances.pop("ripple", None)
        thumb = specs._get_headless("ripple", lambda: RippleSkin)
        self.assertEqual(thumb.card_shape(), (960.0, 540.0))
        specs._cached_instances.pop("ripple", None)


class PerSkinMemory(FreeShapeBase):
    """Cada skin lembra o seu tamanho (mockups/skin-size-memory-switch.html)."""

    def _grip_drag(self, skin, dx, dy):
        grip = skin.get_resize_grip_rect().center()
        g0 = QPointF(1000, 1000)
        with mock.patch.object(skin, "_neighbor_card_sizes", return_value=[]):
            _mouse(skin, QEvent.Type.MouseButtonPress, grip, g0)
            _mouse(skin, QEvent.Type.MouseMove, grip, g0 + QPointF(dx, dy))
            _mouse(skin, QEvent.Type.MouseButtonRelease, grip, g0 + QPointF(dx, dy), Qt.MouseButton.NoButton)

    def test_each_skin_remembers_its_own_size(self):
        ripple = RippleSkin(scale=0.5)
        self._grip_drag(ripple, 60, -40)
        self.assertEqual(config_manager.get_music_card_shape("card_shape_ripple"), (1080.0, 460.0))
        ripple.close()
        for cls in (FullCoverSkin, VinylMusicSkin, CapaEmpilhadaSkin):
            with self.subTest(skin=cls.__name__):
                other = cls(scale=0.5)
                self.assertEqual(other.card_shape(), other._fit_shape(*other.default_shape))
                other.close()
        again = RippleSkin(scale=0.5)
        self.assertEqual(again.card_shape(), (1080.0, 460.0))   # voltou a ela: o tamanho dela
        again.close()

    def test_the_old_shared_shape_counts_until_the_skin_saves_its_own(self):
        config_manager.set_music_card_shape((700.0, 420.0), "card_shape")
        skin = FullCoverSkin(scale=0.5)
        self.assertEqual(skin.card_shape(), (700.0, 420.0))
        skin.close()
        config_manager.set_music_card_shape((800.0, 450.0), "card_shape_fullcover")
        skin = FullCoverSkin(scale=0.5)
        self.assertEqual(skin.card_shape(), (800.0, 450.0))
        skin.close()
        stacked = CapaEmpilhadaSkin(scale=0.5)
        self.assertEqual(stacked.card_shape(), (980.0, 480.0))   # a Capa Empilhada nunca dividiu o antigo
        stacked.close()

    def test_group_side_wins_only_while_grouped(self):
        ripple = RippleSkin(scale=0.5)
        ripple.match_card_size(target_h=200.0)
        ripple.close()
        with mock.patch.object(VinylMusicSkin, "_in_anchor_group", return_value=True):
            vinyl = VinylMusicSkin(scale=0.5)
        self.assertEqual(vinyl.card_shape(), fl.vinyl_fit_shape(960.0, 400.0))   # altura do grupo, largura dela
        self.assertIsNone(config_manager.get_music_card_shape(VinylMusicSkin.SHAPE_KEY))
        vinyl.close()
        with mock.patch.object(VinylMusicSkin, "_in_anchor_group", return_value=False):
            vinyl = VinylMusicSkin(scale=0.5)
        self.assertEqual(vinyl.card_shape(), (960.0, 540.0))    # fora do grupo: a dela
        self.assertIsNone(config_manager.get_music_group_side())   # e o registro velho sai
        vinyl.close()

    def test_corner_drag_drops_the_group_side(self):
        config_manager.set_music_group_side(("h", 200.0))
        with mock.patch.object(RippleSkin, "_in_anchor_group", return_value=True):
            skin = RippleSkin(scale=0.5)
            self.assertEqual(skin.card_shape(), (960.0, 400.0))
            self._grip_drag(skin, 20, 20)
        self.assertIsNone(config_manager.get_music_group_side())
        self.assertEqual(config_manager.get_music_card_shape("card_shape_ripple"), (1000.0, 440.0))
        skin.close()

    def test_default_size_resets_only_this_skin(self):
        config_manager.set_music_card_shape((700.0, 420.0), "card_shape")      # antigo, dividido
        config_manager.set_music_card_shape((600.0, 600.0), "card_shape_stacked")
        skin = FullCoverSkin(scale=0.5)
        self.assertTrue(skin.has_custom_shape())
        skin.reset_card_shape()   # oculta: na hora
        self.assertEqual(skin.card_shape(), (960.0, 540.0))
        self.assertFalse(skin.has_custom_shape())
        skin.close()
        reopened = FullCoverSkin(scale=0.5)
        self.assertEqual(reopened.card_shape(), (960.0, 540.0))   # o antigo não volta a valer
        reopened.close()
        ripple = RippleSkin(scale=0.5)
        self.assertEqual(ripple.card_shape(), (700.0, 420.0))     # as outras seguem como estavam
        ripple.close()
        stacked = CapaEmpilhadaSkin(scale=0.5)
        self.assertTrue(stacked.has_custom_shape())
        stacked.close()

    def test_default_size_animates_when_shown(self):
        config_manager.set_music_card_shape((700.0, 300.0), "card_shape_ripple")
        skin = RippleSkin(scale=0.5)
        skin.show()
        _app.processEvents()
        with mock.patch(ANIM, return_value=True):
            skin.reset_card_shape()
            self.assertTrue(skin.is_shape_animating())
            self.assertEqual(skin.card_shape(), (700.0, 300.0))   # não pulou
            end = time.perf_counter() + 10.0   # sai assim que a mola termina; folga para a suíte na tela
            while skin.is_shape_animating() and time.perf_counter() < end:
                _app.processEvents()
                time.sleep(0.004)
        self.assertEqual(skin.card_shape(), (960.0, 540.0))
        skin.close()


class _FakeWorker(QObject):
    media_updated = Signal(str, str, bool, float, float, object, str)
    _last_is_playing = False
    _last_title = ""

    def send_command(self, *a):
        pass


class SkinSwitchSettle(FreeShapeBase):
    """Trocar de skin na tela: a nova nasce do tamanho da antiga e vai ao dela ao vivo ("Live settle")."""

    def setUp(self):
        super().setUp()
        import os
        import tempfile
        self._cfg = (config_manager.config_path, config_manager._data)
        config_manager.config_path = os.path.join(tempfile.mkdtemp(), "cfg.json")
        config_manager._data = config_manager._default_config()
        config_manager.set_skin_switch_effect("fade")
        config_manager.set_music_card_shape((1300.0, 700.0), "card_shape_vinyl")
        self._patches = [mock.patch(p, return_value=True) for p in (
            ANIM, "app.widgets.music.music_controller.animations_enabled",
            "app.core.widget_animator.animations_enabled")]
        for p in self._patches:
            p.start()
        from app.widgets.music.music_controller import MusicWidgetController
        from PySide6.QtTest import QTest
        self.ctrl = MusicWidgetController(skin_name="ripple", media_worker=_FakeWorker())
        self.ctrl.skin.move(300, 200)
        self.ctrl.show()
        QTest.qWait(300)

    def tearDown(self):
        for p in self._patches:
            p.stop()
        try:
            self.ctrl.skin.close()
        except RuntimeError:
            pass
        config_manager.config_path, config_manager._data = self._cfg
        super().tearDown()

    def _settle(self, skin, timeout=10.0):
        sizes = []
        end = time.perf_counter() + timeout
        while (skin.is_shape_animating() or not sizes) and time.perf_counter() < end:
            _app.processEvents()
            sizes.append(skin.card_shape())
            time.sleep(0.004)
        return sizes

    def test_new_skin_grows_from_the_old_size_to_its_own(self):
        old = self.ctrl.skin
        self.assertEqual(old.card_shape(), (960.0, 540.0))
        self.ctrl.set_skin("vinyl")
        new = self.ctrl.skin
        self.assertIsNot(new, old)
        self.assertFalse(new.is_shape_animating())                  # primeiro a antiga some, depois o tamanho anda
        end = time.perf_counter() + 5.0
        while not new.is_shape_animating() and time.perf_counter() < end:
            _app.processEvents()
            time.sleep(0.002)
        self.assertTrue(new.is_shape_animating())
        sizes = self._settle(new)
        self.assertEqual(new.card_shape(), (1300.0, 700.0))
        self.assertLess(sizes[0][0], 1000.0)                        # começou perto do tamanho da antiga
        self.assertGreater(len({round(w) for w, _h in sizes}), 5)   # passou por quadros intermediários
        heights = [h for _w, h in sizes]
        self.assertEqual(heights, sorted(heights))                  # só cresce: sem dente
        self.assertEqual(config_manager.get_music_card_shape("card_shape_vinyl"), (1300.0, 700.0))

    def test_effect_sees_two_equal_cards_and_the_size_moves_after_it(self):
        config_manager.set_skin_switch_effect("press")
        self.ctrl.set_skin("vinyl")
        new = self.ctrl.skin
        overlay = new._skin_switch_overlay
        self.assertIsNotNone(overlay)
        self.assertEqual(overlay.old.size, overlay.new.size)       # nada é esticado no efeito
        self.assertFalse(new.is_shape_animating())
        overlay.finish()
        self.assertTrue(new.is_shape_animating())
        self._settle(new)
        self.assertEqual(new.card_shape(), (1300.0, 700.0))

    def test_without_animations_the_new_skin_opens_at_its_size(self):
        for p in self._patches:
            p.stop()
        self._patches = [mock.patch(p, return_value=False) for p in (
            ANIM, "app.widgets.music.music_controller.animations_enabled",
            "app.core.widget_animator.animations_enabled")]
        for p in self._patches:
            p.start()
        self.ctrl.set_skin("vinyl")
        self.assertFalse(self.ctrl.skin.is_shape_animating())
        self.assertEqual(self.ctrl.skin.card_shape(), (1300.0, 700.0))


if __name__ == "__main__":
    unittest.main()
