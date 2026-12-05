"""Foto do Vinil tocando (spin_cache.py): mesma imagem do desenho direto, o giro a mantém e qualquer mudança a descarta."""

from unittest import mock

import pytest
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.core.i18n import i18n
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin
from test_music_carry_over import _cover
from test_music_idle_cache import _Borrowed, _max_diff, _shot

# As faixas do formato livre do Vinil: a de sempre, alta e estreita (disco em cima), baixa (botões ao lado da barra)
SHAPES = [(960.0, 540.0), (500.0, 728.0), (1100.0, 360.0), (620.0, 620.0)]


@pytest.fixture
def vinyl():
    QApplication.instance() or QApplication([])
    with mock.patch("app.widgets.music.skins.base_skin.config_manager.set_music_card_shape"):
        s = VinylMusicSkin(scale=0.5)
        s.timer.stop()
        s.on_media_updated("Midnight Drive", "Neon Harbor", True, 85.0, 243.0, _cover(), "spotify")
        s.skip_entrance()
        s.arm_state, s.arm_current_angle = "on", s.play_angle
        yield s
    s.deleteLater()


def _warm(skin, dpr=1.0):
    for _ in range(4):   # skin nova: alguns campos nascem no primeiro quadro
        _shot(skin, dpr)
    assert skin._spin_cache.has_photo()
    return _shot(skin, dpr)


def _spin(skin, deg=23.0, secs=0.4):
    skin.vinyl_angle = (skin.vinyl_angle + deg) % 360.0
    skin.current_time += secs
    skin._update_spin()


def _direct(skin, dpr=1.0):
    with mock.patch.object(skin._spin_cache, "paint", return_value=False):
        return _shot(skin, dpr)


@pytest.mark.parametrize("dpr", [1.0, 1.5, 2.0])
@pytest.mark.parametrize("shape", SHAPES)
def test_photo_plus_live_parts_match_the_direct_drawing(vinyl, shape, dpr):
    vinyl.set_card_shape(*shape)
    _warm(vinyl, dpr)
    for _ in range(3):
        _spin(vinyl)
        cached = _shot(vinyl, dpr)
        assert vinyl._spin_cache.has_photo()
        assert _max_diff(cached, _direct(vinyl, dpr)) <= 3   # só arredondamento de 8 bits


def test_spin_frames_keep_the_photo_and_the_disc_still_turns(vinyl):
    before = _warm(vinyl)
    _spin(vinyl)
    real = VinylMusicSkin._paint_card
    layers = []

    def spy(self, painter, card):
        layers.append(self._spin_layer)
        return real(self, painter, card)

    with mock.patch.object(VinylMusicSkin, "_paint_card", spy):
        after = _shot(vinyl)
    assert layers == ["live"]          # sem redesenhar o parado
    assert after != before


@pytest.mark.parametrize("change", ["hover", "text", "paused", "size", "language", "update"])
def test_any_other_change_discards_the_photo(vinyl, change):
    lang = i18n.current_language
    _warm(vinyl)
    if change == "hover":
        vinyl.hovered_btn = "next"
    elif change == "text":
        vinyl.title_text = "Outra"
    elif change == "paused":
        vinyl.is_playing = False
    elif change == "size":
        vinyl.set_card_shape(800.0, 500.0)
        _direct(vinyl)   # o desenho direto também só assenta no segundo quadro depois de mudar de tamanho
    elif change == "language":
        i18n.set_language("en" if lang == "pt" else "pt")
    else:
        vinyl.update()
    try:
        first = _shot(vinyl)
        assert _max_diff(first, _direct(vinyl)) <= 3   # já no primeiro quadro, o estado novo
    finally:
        i18n.set_language(lang)


def test_the_tick_asks_spin_frames_while_playing_and_full_ones_for_anything_else(vinyl):
    calls = []
    with mock.patch.object(vinyl, "_update_spin", lambda: calls.append("spin")), \
            mock.patch.object(VinylMusicSkin, "update", lambda self, *a: calls.append("full")):
        vinyl.current_palette = vinyl.target_palette
        vinyl._on_physics_tick()
        assert calls == ["spin"]
        calls.clear()
        vinyl.hovered_btn = None
        vinyl.arm_state, vinyl.arm_anim_start = "landing", 0.0   # o braço pousando: muda mais que o giro
        vinyl._on_physics_tick()
        assert calls == ["full"]


def test_scaled_drawing_skips_the_photo(vinyl):
    _warm(vinyl)
    img = QImage(400, 300, QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(img)
    p.scale(0.7, 0.7)   # miniatura: a foto não serve pixel a pixel
    layers = []
    real = VinylMusicSkin._paint_card

    def spy(self, painter, card):
        layers.append(self._spin_layer)
        return real(self, painter, card)

    with mock.patch.object(VinylMusicSkin, "_paint_card", spy), \
            mock.patch(f"{VinylMusicSkin.__module__}.QPainter", _Borrowed(p)):
        vinyl.paintEvent(None)
    p.end()
    assert layers == [None]
