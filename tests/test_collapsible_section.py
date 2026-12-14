"""Galeria de temas do Timer: recolhe (animada) quando a skin ativa não aceita temas, e volta ao trocar de skin."""

import sys
import unittest
from unittest import mock

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from app.hub.components import collapsible_section as cs
from app.hub.components.collapsible_section import CollapsibleSection
from skin_pack_fixture import fake_skin_pack


def _finish(section, timeout_ms=3000):
    """Espera a animação acabar (o relógio de animações do Qt pode atrasar quando outros testes ocupam o loop)."""
    waited = 0
    while section.is_animating() and waited < timeout_ms:
        QTest.qWait(20)
        waited += 20


def _section(opened=True):
    host = QWidget()
    lay = QVBoxLayout(host)
    inner = QWidget()
    QVBoxLayout(inner).addWidget(QLabel("conteudo"))
    section = CollapsibleSection(inner, gap=18, opened=opened)
    lay.addWidget(section)
    host.resize(400, 300)
    host.show()
    return host, section, inner


class CollapsibleSectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_starts_in_the_requested_state(self):
        _host, section, _ = _section(opened=False)
        self.assertFalse(section.isVisible())
        _host2, section2, _ = _section(opened=True)
        self.assertTrue(section2.isVisible())

    def test_collapse_animates_then_hides(self):
        _host, section, _inner = _section()
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            section.set_open(False)
            self.assertTrue(section.is_animating())
            self.assertTrue(section.isVisible())          # ainda recolhendo
            _finish(section)
        self.assertFalse(section.isVisible())
        self.assertFalse(section.is_open())

    def test_expand_restores_full_size_without_height_limit(self):
        _host, section, inner = _section(opened=False)
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            section.set_open(True)
            _finish(section)
        self.assertTrue(section.isVisible())
        self.assertEqual(section.height(), section._natural_height(section.width()))   # altura natural cheia
        self.assertEqual(inner.height(), section.height() - 18)                          # o conteudo nunca foi espremido
        self.assertIsNone(section._snapshot)        # a foto so existe durante a animacao
        self.assertTrue(inner.isVisible())           # os widgets reais voltam ao fim

    def test_content_is_never_squeezed_while_animating(self):
        _host, section, inner = _section()
        full = inner.height()
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            section.set_open(False)
            for _ in range(6):
                QTest.qWait(25)
                self.assertEqual(inner.height(), full)          # so a secao muda de altura; o conteudo e cortado
                self.assertLessEqual(section.height(), full + 18)
            _finish(section)

    def test_height_only_shrinks_while_collapsing(self):
        _host, section, _inner = _section()
        heights = []
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            section.set_open(False)
            while section.is_animating():
                QTest.qWait(10)
                heights.append(section.height())
        self.assertEqual(heights, sorted(heights, reverse=True))   # nunca cresce no meio (era o "tranco")

    def test_opening_really_animates(self):
        """Regressao: setStartValue/setEndValue emitiam valueChanged e a abertura durava 1 ms (a galeria so aparecia)."""
        _host, section, _inner = _section()
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            section.set_open(False)
            _finish(section)
            values = []
            section._anim.valueChanged.connect(lambda v: values.append(float(v)))
            section.set_open(True)
            self.assertGreaterEqual(section._anim.duration(), cs.DURATION_MS - 1)
            _finish(section)
        self.assertGreater(len(values), 5)
        self.assertEqual(values, sorted(values))   # so cresce, sem pular para o fim e voltar

    def test_instant_when_system_animations_are_off(self):
        _host, section, _inner = _section()
        with mock.patch.object(cs, "animations_enabled", return_value=False):
            section.set_open(False)
        self.assertFalse(section.is_animating())
        self.assertFalse(section.isVisible())

    def test_reversing_midway_continues_from_the_current_point(self):
        _host, section, _inner = _section()
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            section.set_open(False)
            QTest.qWait(cs.DURATION_MS // 3)
            section.set_open(True)
            _finish(section)
        self.assertTrue(section.isVisible())
        self.assertTrue(section.is_open())

    def test_card_keeps_rounded_corners_and_border_while_collapsing(self):
        """A foto não é cortada reto: na altura visível o cartão tem cantos arredondados e a borda de baixo."""
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QFrame

        host = QWidget()
        lay = QVBoxLayout(host)
        card = QFrame()
        card.setObjectName("Card")
        card.setStyleSheet("QFrame#Card { background: #ffffff; border: 1px solid #d02020; border-radius: 12px; }")
        filler = QWidget()
        filler.setFixedHeight(180)
        QVBoxLayout(card).addWidget(filler)   # a seção mede o conteúdo pelo layout (como o cartão de temas)
        section = CollapsibleSection(card, gap=16, opened=True)
        lay.addWidget(section)
        host.resize(400, 320)
        host.show()
        QTest.qWait(20)
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            section.set_open(False)
            section._anim.pause()
            section._on_progress(0.6)   # parado no meio: a foto ainda bem visível
            image = QImage(section.size(), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(0)
            section.render(image, QPoint(0, 0), section.rect(), QWidget.RenderFlag.DrawChildren)
            bottom = section.height() - 1
            self.assertLess(section.height() - 16, 200)                     # cortada: menor que o cartão
            self.assertEqual(image.pixelColor(0, bottom).alpha(), 0)        # canto de baixo arredondado (vazio)
            edge = image.pixelColor(section.width() // 2, bottom)          # a borda de baixo foi desenhada
            self.assertGreater(edge.alpha(), 0)
            self.assertGreater(edge.red(), edge.green() + 40)               # na cor da borda do cartão
            self.assertEqual(image.pixelColor(0, 16).alpha(), 0)            # canto de cima também
            section._anim.resume()
            _finish(section)

    def test_title_never_crosses_the_top_edge_of_the_frame(self):
        """A foto desliza `SLIDE_PX` dentro da moldura: o título do cartão (~24 px abaixo da borda) tem de ficar sempre
        abaixo da aresta de cima, senão aparece cortado ao meio e fora do cartão durante a animação."""
        from PySide6.QtWidgets import QFrame

        card = QFrame()
        card.setObjectName("Card")
        card.setStyleSheet("QFrame#Card { background: #ffffff; border: 1px solid #d02020; border-radius: 12px; }"
                           "QLabel { color: #000000; font-size: 14px; font-weight: 600; background: transparent; }")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 20, 22, 22)   # as margens do cartão de temas
        lay.addWidget(QLabel("Tema visual"))
        filler = QWidget()
        filler.setFixedHeight(120)
        lay.addWidget(filler)
        card.resize(300, 200)
        card.show()
        QTest.qWait(20)
        image = card.grab().toImage()
        first_text_row = next(y for y in range(2, 80)
                              if any(image.pixelColor(x, y).lightness() < 120 for x in range(20, 140)))
        self.assertLess(cs.SLIDE_PX, first_text_row - 2)
        card.close()


class TimerPageThemeGalleryTests(unittest.TestCase):
    """Roda com um pacote de skin sintético (uma skin com arte própria, que não aceita temas) em vez de uma arte real."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        ctx = fake_skin_pack("art-skin")
        self.pack = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def test_gallery_follows_the_active_skin(self):
        from app.hub.pages import TimerPage
        page = TimerPage()
        page.resize(900, 900)
        page.show()
        self.addCleanup(page.close)
        ctrl = page.bridge.timer_controller
        original = ctrl.active_skin_name
        self.addCleanup(ctrl.set_skin, original)
        with mock.patch.object(cs, "animations_enabled", return_value=False):
            ctrl.set_skin(self.pack.id)
            self.assertFalse(page.theme_section.isVisible())
            self.assertFalse(page.theme_picker.isVisible())
            ctrl.set_skin("windows")
            self.assertTrue(page.theme_section.isVisible())
            self.assertTrue(page.theme_picker.isVisible())

    def test_nothing_above_the_gallery_moves_while_it_animates(self):
        """Regressao do "tranco": a sobra de altura virava vaos entre os cards e empurrava a skin para baixo."""
        from PySide6.QtCore import QPoint
        from app.hub.pages import TimerPage
        for height in (700, 1100):
            page = TimerPage()
            page.resize(900, height)
            page.show()
            self.addCleanup(page.close)
            QTest.qWait(100)
            ctrl = page.bridge.timer_controller
            original = ctrl.active_skin_name
            self.addCleanup(ctrl.set_skin, original)
            ctrl.set_skin("windows")
            _finish(page.theme_section)
            rest = page.sk_header.mapTo(page, QPoint(0, 0)).y()
            seen = []
            with mock.patch.object(cs, "animations_enabled", return_value=True):
                for skin in (self.pack.id, "windows"):
                    ctrl.set_skin(skin)
                    while page.theme_section.is_animating():
                        QTest.qWait(8)
                        seen.append(page.sk_header.mapTo(page, QPoint(0, 0)).y())
            self.assertTrue(seen)
            self.assertEqual(set(seen), {rest}, f"viewport {height}")

    def test_live_widgets_are_hidden_while_animating(self):
        """Anima uma foto do conteudo: os cards nao sao repintados a cada quadro (era o tearing)."""
        _host, section, inner = _section()
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            section.set_open(False)
            self.assertIsNotNone(section._snapshot)
            self.assertFalse(inner.isVisible())
            _finish(section)

    def test_music_gallery_only_for_the_stacked_cover(self):
        from app.hub.pages import MusicPage
        page = MusicPage()
        page.resize(900, 900)
        page.show()
        self.addCleanup(page.close)
        ctrl = page.bridge.music_controller
        original = ctrl.active_skin_name
        self.addCleanup(page.bridge.set_music_skin, original)
        with mock.patch.object(cs, "animations_enabled", return_value=False):
            page.bridge.set_music_skin("vinyl")
            self.assertFalse(page.theme_section.isVisible())
            page.bridge.set_music_skin("capa_empilhada")
            self.assertTrue(page.theme_section.isVisible())

    def test_skin_card_keeps_its_size_while_the_gallery_animates(self):
        """Regressao do "espasmo": com a pagina maior que a janela, o layout espremia o card de skins a cada quadro."""
        from app.hub.pages import TimerPage
        for height in (420, 760):
            page = TimerPage()
            page.resize(1000, height)
            page.show()
            self.addCleanup(page.close)
            QTest.qWait(100)
            card = page.sk_header.parentWidget()
            ctrl = page.bridge.timer_controller
            original = ctrl.active_skin_name
            self.addCleanup(ctrl.set_skin, original)
            ctrl.set_skin("windows")
            _finish(page.theme_section)
            rest = card.height()
            seen = []
            with mock.patch.object(cs, "animations_enabled", return_value=True):
                for skin in (self.pack.id, "windows"):
                    ctrl.set_skin(skin)
                    while page.theme_section.is_animating():
                        QTest.qWait(5)
                        seen.append(card.height())
            self.assertTrue(seen)
            self.assertEqual(set(seen), {rest}, f"janela de {height}px")
            self.assertEqual(card.minimumHeight(), 0)   # a trava sai no fim

    def test_only_skins_with_art_of_their_own_opt_out(self):
        from app.widgets.timer.skins import init_timer_skin_specs
        flags = {s.id: s.supports_themes for s in init_timer_skin_specs()}
        self.assertTrue(flags["windows"])
        self.assertFalse(flags[self.pack.id])

    def test_collapsing_from_nothing_dot_keeps_its_gallery_and_never_jumps(self):
        """Regressão: ao recolher de Nothing Dot para Anel de Foco, a página trocava para a galeria Windows
        antes de fotografar — mostrando outra skin e dando um salto de altura (+63 px) antes de encolher."""
        from app.hub.pages import TimerPage
        page = TimerPage()
        page.resize(900, 700)
        page.show()
        self.addCleanup(page.close)
        QTest.qWait(100)
        ctrl = page.bridge.timer_controller
        original = ctrl.active_skin_name
        self.addCleanup(ctrl.set_skin, original)
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            ctrl.set_skin("nothing_dot")
            _finish(page.theme_section)
            QTest.qWait(40)
            start_h = page.theme_section.height()
            heights = [start_h]
            ctrl.set_skin("focus_ring")
            # A galeria Nothing Dot continua sendo a fotografada ao recolher (nunca troca para a do Windows)
            self.assertTrue(page.theme_picker.isHidden())
            self.assertFalse(page.nothing_theme_picker.isHidden())
            while page.theme_section.is_animating():
                QTest.qWait(15)
                heights.append(page.theme_section.height())
            self.assertEqual(heights, sorted(heights, reverse=True))
            self.assertEqual(heights[0], start_h)

    def test_mid_collapse_switch_to_other_gallery_expands_monotonically(self):
        """Trocar de Nothing Dot -> Anel de Foco -> Padrão no meio do recolhimento atualiza a foto para a
        galeria Padrão e continua da altura atual na tela sem esticar para 1 coluna nem dar tranco no fim."""
        from app.hub.pages import TimerPage
        page = TimerPage()
        page.resize(900, 700)
        page.show()
        self.addCleanup(page.close)
        QTest.qWait(100)
        ctrl = page.bridge.timer_controller
        original = ctrl.active_skin_name
        self.addCleanup(ctrl.set_skin, original)
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            ctrl.set_skin("nothing_dot")
            _finish(page.theme_section)
            QTest.qWait(40)
            ctrl.set_skin("focus_ring")
            QTest.qWait(cs.DURATION_MS // 3)
            mid_h = page.theme_section.height()
            ctrl.set_skin("windows")
            self.assertFalse(page.theme_picker.isHidden())
            self.assertTrue(page.nothing_theme_picker.isHidden())
            heights = [mid_h, page.theme_section.height()]
            while page.theme_section.is_animating():
                QTest.qWait(15)
                heights.append(page.theme_section.height())
            QTest.qWait(30)
            heights.append(page.theme_section.height())
            self.assertEqual(heights, sorted(heights))

    def test_parent_block_stays_in_lockstep_on_every_paint(self):
        """Regressão do jitter/borda dupla: antes, setFixedHeight disparava um Paint intermediário com a seção
        já na altura nova enquanto skin_block e o card abaixo ainda estavam na altura velha (cortando a borda de
        baixo ao abrir e duplicando a borda de Tamanho ao recolher)."""
        from PySide6.QtCore import QEvent, QObject
        from app.hub.pages import TimerPage

        page = TimerPage()
        page.resize(1000, 850)
        page.show()
        self.addCleanup(page.close)
        QTest.qWait(100)
        ctrl = page.bridge.timer_controller
        original = ctrl.active_skin_name
        self.addCleanup(ctrl.set_skin, original)

        sec = page.theme_section
        block = sec.parentWidget()
        skin_card = block.layout().itemAt(0).widget()
        mismatches = []

        class PaintSpy(QObject):
            def eventFilter(self, obj, ev):
                if obj is sec and ev.type() == QEvent.Type.Paint and sec.is_animating():
                    if block.height() != skin_card.height() + sec.height():
                        mismatches.append((sec.height(), block.height(), skin_card.height()))
                return False

        spy = PaintSpy()
        sec.installEventFilter(spy)
        self.addCleanup(sec.removeEventFilter, spy)

        with mock.patch.object(cs, "animations_enabled", return_value=True):
            ctrl.set_skin("nothing_dot")
            _finish(sec)
            mismatches.clear()
            for skin in ("focus_ring", "nothing_dot"):
                ctrl.set_skin(skin)
                _finish(sec)
        self.assertEqual(mismatches, [])

    def test_card_shell_remains_visible_until_after_title_fades_out(self):
        """A moldura do cartão (fundo + borda) fica firme enquanto o título ainda está visível, e o título
        some por completo antes da moldura apagar — evitando o nome 'Tema visual' flutuando fora do cartão."""
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QFrame

        host = QWidget()
        lay = QVBoxLayout(host)
        card = QFrame()
        card.setObjectName("Card")
        card.setStyleSheet(
            "QFrame#Card { background: #171619; border: 1px solid #d02020; border-radius: 12px; }"
            "QLabel { color: #ffffff; font-size: 14px; font-weight: 600; background: transparent; }"
        )
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(22, 20, 22, 22)
        card_lay.addWidget(QLabel("Tema visual"))
        filler = QWidget()
        filler.setFixedHeight(160)
        card_lay.addWidget(filler)
        section = CollapsibleSection(card, gap=16, opened=True)
        lay.addWidget(section)
        host.resize(400, 320)
        host.show()
        self.addCleanup(host.close)
        QTest.qWait(20)

        with mock.patch.object(cs, "animations_enabled", return_value=True):
            section.set_open(False)
            section._anim.pause()
            # No ponto em que o título acaba de sumir (CONTENT_FADE_START), a moldura do cartão ainda está firme
            section._on_progress(cs.CONTENT_FADE_START)
            img = QImage(section.size(), QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(0)
            section.render(img, QPoint(0, 0), section.rect(), QWidget.RenderFlag.DrawChildren)
            top_border = img.pixelColor(section.width() // 2, 16)
            self.assertGreater(top_border.alpha(), 180)
            self.assertGreater(top_border.red(), top_border.green() + 40)
            # Nenhum pixel branco do texto 'Tema visual' sobra visível quando prog <= CONTENT_FADE_START
            bright_text_px = sum(
                1 for y in range(18, section.height() - 2) for x in range(16, 160)
                if img.pixelColor(x, y).lightness() > 80
            )
            self.assertEqual(bright_text_px, 0)
            section._anim.resume()
            _finish(section)

    def test_switching_between_two_themed_skins_animates_with_morph_and_zero_tearing(self):
        """Regressão de themeCard_ScreenTearing.mp4: trocar entre Padrão e Nothing Dot deve animar com morph
        suave (foto antiga -> nova), esconder os widgets vivos durante a troca (zero quadro espremido/esticado),
        mover a altura de forma monotônica e manter skin_block em lockstep a cada Paint."""
        from PySide6.QtCore import QEvent, QObject
        from app.hub.pages import TimerPage

        page = TimerPage()
        page.resize(960, 820)
        page.show()
        self.addCleanup(page.close)
        QTest.qWait(100)
        ctrl = page.bridge.timer_controller
        original = ctrl.active_skin_name
        self.addCleanup(ctrl.set_skin, original)

        sec = page.theme_section
        block = sec.parentWidget()
        skin_card = block.layout().itemAt(0).widget()
        mismatches = []

        class PaintSpy(QObject):
            def eventFilter(self, obj, ev):
                if obj is sec and ev.type() == QEvent.Type.Paint and sec.is_animating():
                    if block.height() != skin_card.height() + sec.height():
                        mismatches.append((sec.height(), block.height(), skin_card.height()))
                return False

        spy = PaintSpy()
        sec.installEventFilter(spy)
        self.addCleanup(sec.removeEventFilter, spy)

        with mock.patch.object(cs, "animations_enabled", return_value=False):
            ctrl.set_skin("windows")
        QTest.qWait(30)
        win_h = sec.height()
        skin_card_h = skin_card.height()

        with mock.patch.object(cs, "animations_enabled", return_value=True):
            # 1. Padrão -> Nothing Dot (encolhe com morph)
            ctrl.set_skin("nothing_dot")
            self.assertTrue(sec.is_animating())
            self.assertIsNotNone(sec._morph)
            self.assertFalse(sec._content.isVisible())
            down_heights = [sec.height()]
            while sec.is_animating():
                self.assertFalse(sec._content.isVisible())
                self.assertEqual(skin_card.height(), skin_card_h)
                QTest.qWait(12)
                down_heights.append(sec.height())
            QTest.qWait(30)
            nothing_h = sec.height()
            down_heights.append(nothing_h)
            self.assertGreater(win_h, nothing_h)
            self.assertEqual(down_heights, sorted(down_heights, reverse=True))
            self.assertTrue(sec._content.isVisible())
            self.assertFalse(page.nothing_theme_picker.isHidden())

            # 2. Nothing Dot -> Padrão (cresce com morph, sem quadro espremido)
            ctrl.set_skin("windows")
            self.assertTrue(sec.is_animating())
            self.assertIsNotNone(sec._morph)
            self.assertFalse(sec._content.isVisible())
            up_heights = [sec.height()]
            while sec.is_animating():
                self.assertFalse(sec._content.isVisible())
                self.assertEqual(skin_card.height(), skin_card_h)
                QTest.qWait(12)
                up_heights.append(sec.height())
            QTest.qWait(30)
            up_heights.append(sec.height())
            self.assertEqual(up_heights, sorted(up_heights))
            self.assertEqual(sec.height(), win_h)
            self.assertTrue(sec._content.isVisible())
            self.assertFalse(page.theme_picker.isHidden())

        self.assertEqual(mismatches, [])

    def test_interrupting_morph_midway_to_reverse_or_collapse_never_jumps(self):
        """Interromper um morph no meio (invertendo para a outra galeria ou recolhendo para Anel de Foco)
        continua da altura atual na tela sem salto nem deixar o conteúdo oculto."""
        from app.hub.pages import TimerPage

        page = TimerPage()
        page.resize(960, 820)
        page.show()
        self.addCleanup(page.close)
        QTest.qWait(100)
        ctrl = page.bridge.timer_controller
        original = ctrl.active_skin_name
        self.addCleanup(ctrl.set_skin, original)
        sec = page.theme_section

        with mock.patch.object(cs, "animations_enabled", return_value=False):
            ctrl.set_skin("windows")
        QTest.qWait(30)
        win_h = sec.height()

        with mock.patch.object(cs, "animations_enabled", return_value=True):
            # Reversão no meio do morph (windows -> nothing_dot -> windows)
            ctrl.set_skin("nothing_dot")
            QTest.qWait(cs.MORPH_DURATION_MS // 3)
            ctrl.set_skin("windows")
            self.assertTrue(sec.is_animating())
            _finish(sec)
            self.assertTrue(sec.isVisible())
            self.assertTrue(sec._content.isVisible())
            self.assertEqual(sec.height(), win_h)

            # Recolher saindo direto do meio de um morph (windows -> nothing_dot -> focus_ring)
            ctrl.set_skin("nothing_dot")
            QTest.qWait(cs.MORPH_DURATION_MS // 3)
            mid_h = sec.height()
            ctrl.set_skin("focus_ring")
            heights = [mid_h, sec.height()]
            while sec.is_animating():
                QTest.qWait(12)
                heights.append(sec.height())
            self.assertFalse(sec.isVisible())
            self.assertEqual(heights, sorted(heights, reverse=True))

    def test_nothing_dot_theme_card_has_localized_subtitle_and_badge(self):
        """Nothing Dot do Timer mostra descrição abaixo do título (pt/en) e o selo EM USO igual ao Padrão."""
        from app.core.i18n import i18n
        from app.hub.pages import TimerPage

        page = TimerPage()
        page.resize(960, 820)
        page.show()
        self.addCleanup(page.close)
        prev_lang = i18n.current_language
        self.addCleanup(lambda: (i18n.set_language(prev_lang), page.retranslate_ui()))

        card = page.nothing_theme_picker
        i18n.set_language("pt")
        page.retranslate_ui()
        pt_sub = card.sub.text().strip()
        self.assertTrue(pt_sub)
        self.assertFalse(card.sub.isHidden())

        i18n.set_language("en")
        page.retranslate_ui()
        en_sub = card.sub.text().strip()
        self.assertTrue(en_sub)
        self.assertNotEqual(pt_sub, en_sub)
        self.assertEqual(card._grid._min_card_width, page.theme_picker._grid._min_card_width)
        self.assertTrue(all(c._show_badge for c in card._cards.values()))

    def test_weather_and_performance_pages_morph_between_skin_cards_in_single_deck(self):
        """Clima (Nothing Dot <-> Meia-noite) e Desempenho (Nothing Dot <-> Mínima) morfeiam num único deck."""
        from app.hub.performance_page import PerformancePage
        from app.hub.weather_page import WeatherPage
        from app.widgets.performance.card_state import SKIN_MINIMAL, SKIN_NOTHING_DOT
        from app.widgets.weather import font_skins

        w_page = WeatherPage()
        w_page.resize(960, 820)
        w_page.show()
        self.addCleanup(w_page.close)
        QTest.qWait(80)
        w_orig = w_page.controller.active_skin_name
        self.addCleanup(lambda: w_page.bridge.set_weather_skin(w_orig))
        with mock.patch.object(cs, "animations_enabled", return_value=False):
            w_page.bridge.set_weather_skin(font_skins.NOTHING_DOT_SKIN)
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            w_page.bridge.set_weather_skin(font_skins.MIDNIGHT_SKIN)
            self.assertTrue(w_page.theme_section.is_animating())
            self.assertIsNotNone(w_page.theme_section._morph)
            _finish(w_page.theme_section)
            self.assertEqual(w_page.theme_section.active_key(), "midnight")

        p_page = PerformancePage()
        p_page.resize(960, 820)
        p_page.show()
        self.addCleanup(p_page.close)
        QTest.qWait(80)
        p_orig = p_page.controller.active_skin_name
        self.addCleanup(lambda: p_page.bridge.set_performance_skin(p_orig))
        with mock.patch.object(cs, "animations_enabled", return_value=False):
            p_page.bridge.set_performance_skin(SKIN_NOTHING_DOT)
        with mock.patch.object(cs, "animations_enabled", return_value=True):
            p_page.bridge.set_performance_skin(SKIN_MINIMAL)
            self.assertTrue(p_page.theme_section.is_animating())
            self.assertIsNotNone(p_page.theme_section._morph)
            _finish(p_page.theme_section)
            self.assertEqual(p_page.theme_section.active_key(), SKIN_MINIMAL)


if __name__ == "__main__":
    unittest.main()
