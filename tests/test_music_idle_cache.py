"""Fotos do fundo ocioso: mesma imagem do desenho direto, e qualquer mudança as descarta."""

from unittest import mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.core.i18n import i18n
from app.hub.theme import THEME_DARK, THEME_LIGHT, THEME_TRUE_DARK
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.ripple_skin import RippleSkin
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin

SKINS = (VinylMusicSkin, FullCoverSkin, RippleSkin)
HUB = "app.widgets.music.skins.idle_backdrop.live_hub_theme"


def _shot(skin, dpr=1.0):
    """O cartão como o paintEvent o desenha, numa tela de escala `dpr`."""
    img = QImage(round(skin.width() * dpr), round(skin.height() * dpr), QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                     | QPainter.RenderHint.TextAntialiasing)
    with mock.patch(f"{type(skin).__module__}.QPainter", _Borrowed(p)):
        skin.paintEvent(None)
    p.end()
    return img


class _Borrowed:
    """No lugar de QPainter(self) dentro do paintEvent: devolve o pintor da imagem; o resto é o QPainter de verdade."""

    def __init__(self, painter):
        self._painter = painter

    def __call__(self, _device):
        return self._painter

    def __getattr__(self, name):
        return getattr(QPainter, name)


def _warm(skin, dpr=1.0):
    for _ in range(4):   # skin nova: alguns campos nascem no primeiro quadro
        _shot(skin, dpr)
    assert skin._idle_cache._front is not None
    return _shot(skin, dpr)


def _max_diff(a, b):
    x, y = bytes(a.constBits()), bytes(b.constBits())
    assert len(x) == len(y)
    return max(abs(p - q) for p, q in zip(x, y))


@pytest.fixture(params=SKINS)
def skin(request):
    _app = QApplication.instance() or QApplication([])
    s = request.param(scale=0.5)
    s.timer.stop()
    yield s
    s.deleteLater()


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 2.0])
@pytest.mark.parametrize("theme", [THEME_LIGHT, THEME_DARK, THEME_TRUE_DARK])
def test_cached_picture_matches_the_direct_drawing(skin, theme, dpr):
    with mock.patch(HUB, return_value=theme):
        for magnet in (0.0, 0.9):
            skin._orb_magnet.m, skin._orb_magnet.x, skin._orb_magnet.y = magnet, 300.0, 120.0
            cached = _warm(skin, dpr)
            with mock.patch.object(skin._idle_cache, "paint", return_value=False):
                direct = _shot(skin, dpr)
            assert _max_diff(cached, direct) <= 3   # só arredondamento de 8 bits


def test_orb_frames_keep_the_picture_and_the_orbs_still_move(skin):
    with mock.patch("app.widgets.music.skins.idle_cache.animations_enabled", return_value=True):
        before = _warm(skin)
        skin._idle_phase_sec += 4.0
        skin._orb_magnet.m, skin._orb_magnet.x, skin._orb_magnet.y = 0.8, 200.0, 100.0
        skin._update_orbs()
        with mock.patch.object(skin, "_paint_card", side_effect=AssertionError("redesenhou tudo")):
            after = _shot(skin)
    assert after != before


@pytest.mark.parametrize("change", ["hover", "text", "playing", "size", "language", "theme", "update"])
def test_any_change_discards_the_picture(skin, change):
    lang = i18n.current_language
    with mock.patch(HUB, return_value=THEME_LIGHT) as hub:
        _warm(skin)
        if change == "hover":
            skin.hovered_btn = "next"
        elif change == "text":
            skin.title_text = "Outra"
        elif change == "playing":
            skin.is_playing = True
        elif change == "size":
            skin.set_card_shape(800.0, 500.0)
            with mock.patch.object(skin._idle_cache, "paint", return_value=False):
                _shot(skin)   # o desenho direto também só assenta no segundo quadro depois de mudar de tamanho
        elif change == "language":
            i18n.set_language("en" if lang == "pt" else "pt")
        elif change == "theme":
            hub.return_value = THEME_DARK
        else:
            skin.update()
        try:
            first = _shot(skin)
            with mock.patch.object(skin._idle_cache, "paint", return_value=False):
                assert _max_diff(first, _shot(skin)) <= 3   # já no primeiro quadro, o estado novo
        finally:
            i18n.set_language(lang)
