"""Miniaturas do Music no Hub: fundo ocioso do app sem orbes, Capa Empilhada preta e âmbar, texto no idioma do app."""

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.core.i18n import i18n
from app.core.preview_card import PreviewCard
from app.hub.components.preview_stage import PreviewStage
from app.hub.theme import THEME_DARK, THEME_LIGHT, THEME_TRUE_DARK
from app.widgets.music.skins import idle_backdrop, specs, stack_theme, stack_theme_specs

IDLE_SKINS = ("vinyl", "fullcover", "ripple")


@pytest.fixture(autouse=True)
def _clean():
    _app = QApplication.instance() or QApplication([])
    lang = i18n.current_language
    specs._cached_instances.clear()
    yield
    specs._cached_instances.clear()
    i18n.set_language(lang)


def _spec(skin_id):
    return next(s for s in specs.init_music_skin_specs() if s.id == skin_id)


def _paint(spec, theme):
    img = QImage(490, 270, QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    spec.paint(p, QRectF(0, 0, 490, 270), spec.mock_state(), theme)
    p.end()
    return img


@pytest.mark.parametrize("skin_id", IDLE_SKINS)
def test_idle_previews_follow_the_hub_theme(skin_id):
    spec = _spec(skin_id)
    lum = [_paint(spec, th).pixelColor(150, 30).lightness() for th in (THEME_LIGHT, THEME_DARK, THEME_TRUE_DARK)]
    assert lum[0] > 180 and lum[1] < 90 and lum[2] < 60
    assert idle_backdrop._preview_hub is None   # o widget de verdade não herda o modo de miniatura


def test_preview_has_no_orbs_and_the_real_widget_keeps_them():
    def shot(phase):
        img = QImage(480, 270, QImage.Format.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        idle_backdrop.render_idle_dot_dual_aura(p, QRectF(0, 0, 480, 270), phase, hub=THEME_DARK)
        p.end()
        return img

    assert shot(0.0) != shot(5.0)
    with idle_backdrop.still_preview(THEME_DARK):
        assert shot(0.0) == shot(5.0)


def test_stacked_cover_is_black_with_amber_in_both_galleries():
    for spec in (_spec("capa_empilhada"), stack_theme_specs.make_theme_spec("x", "X", stack_theme.DEFAULT_THEME)):
        img = _paint(spec, THEME_LIGHT)
        assert img.pixelColor(45, 45).lightness() < 40          # capa preta
        logo = [img.pixelColor(x, y) for x in range(70, 170, 2) for y in range(80, 160, 2)]
        assert any(c.red() > 220 and 130 < c.green() < 190 and c.blue() < 110 for c in logo)
        card = img.pixelColor(460, 120)
        assert 20 <= card.hue() <= 45                            # cartão âmbar suave


def test_stack_theme_preview_keeps_the_card_size():
    spec = stack_theme_specs.make_theme_spec("x", "X", stack_theme.DEFAULT_THEME)
    size = spec.natural_size(spec.mock_state())
    assert (int(size.width()), int(size.height())) == (490, 240)


@pytest.mark.parametrize("skin_id", (*IDLE_SKINS, "capa_empilhada"))
def test_preview_text_follows_the_language(skin_id):
    spec = _spec(skin_id)
    i18n.set_language("pt")
    pt = _paint(spec, THEME_LIGHT)
    assert specs._cached_instances[skin_id].title_text == "Nome da Música"
    i18n.set_language("en")
    assert _paint(spec, THEME_LIGHT) != pt
    assert specs._cached_instances[skin_id].title_text == "Song Name"


@pytest.mark.parametrize("make", (lambda s: PreviewCard(spec=s), lambda s: PreviewStage(spec=s)))
def test_a_card_already_on_screen_redraws_in_the_new_language(make):
    i18n.set_language("pt")
    card = make(_spec("fullcover"))
    card.resize(300, 220)
    card.grab()
    old = card._cached_pixmap.toImage()
    i18n.set_language("en")
    card.grab()
    assert card._cached_pixmap.toImage() != old
    card.deleteLater()
