"""Testes do fundo ocioso Dot-Matrix Dual Aura para Vinyl, Full Cover e Ripple."""

import sys
from unittest import mock

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.hub.theme import THEME_DARK, THEME_LIGHT, THEME_TRUE_DARK
from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.idle_backdrop import (
    IDLE_DRIFT_INTERVAL,
    idle_backdrop_palette,
    invalidate_idle_backdrop_cache,
    render_idle_dot_dual_aura,
)
from app.widgets.music.skins.ripple_skin import RippleSkin
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin


def _ensure_app():
    return QApplication.instance() or QApplication(sys.argv)


def _hub_theme(theme):
    """
    Força o tema do Hub nos dois lugares onde ele é lido: `idle_backdrop` importa `live_hub_theme` pelo nome, então
    trocar só o de `nothing_theme` não chega lá, e o teste passava a depender do tema real do PC (Sistema escurece à
    noite).
    """
    from contextlib import ExitStack
    stack = ExitStack()
    stack.enter_context(mock.patch("app.core.nothing_theme.live_hub_theme", return_value=theme))
    stack.enter_context(mock.patch("app.widgets.music.skins.idle_backdrop.live_hub_theme", return_value=theme))
    return stack


def test_only_three_skins_opt_in_to_app_idle_backdrop():
    assert VinylMusicSkin.USES_APP_IDLE_BACKDROP is True
    assert FullCoverSkin.USES_APP_IDLE_BACKDROP is True
    assert RippleSkin.USES_APP_IDLE_BACKDROP is True
    assert CapaEmpilhadaSkin.USES_APP_IDLE_BACKDROP is False


@pytest.mark.parametrize(
    "hub_theme,expected_base_hex",
    [
        (THEME_LIGHT, THEME_LIGHT.widget_bg.lower()),
        (THEME_DARK, THEME_DARK.widget_bg.lower()),
        (THEME_TRUE_DARK, THEME_TRUE_DARK.widget_bg.lower()),
    ],
)
def test_idle_backdrop_reacts_to_light_dark_and_oled(hub_theme, expected_base_hex):
    _ensure_app()
    invalidate_idle_backdrop_cache()
    pal = idle_backdrop_palette(hub_theme)
    assert pal.base.name().lower() == expected_base_hex
    assert pal.is_dark is hub_theme.is_dark

    img = QImage(480, 270, QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    render_idle_dot_dual_aura(p, QRectF(0, 0, 480, 270), phase_sec=3.5, hub=hub_theme, animate=True)
    p.end()

    # Garante que a luminância média acompanha o tema (claro > escuro > OLED)
    c = img.pixelColor(240, 135)
    lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
    if hub_theme is THEME_LIGHT:
        assert lum > 200
    elif hub_theme is THEME_DARK:
        assert 20 <= lum <= 90
    else:
        assert lum < 55


@pytest.mark.parametrize("cls", [VinylMusicSkin, FullCoverSkin, RippleSkin])
@pytest.mark.parametrize("hub_theme", [THEME_LIGHT, THEME_DARK, THEME_TRUE_DARK])
def test_three_skins_paint_cleanly_in_idle_for_all_themes(cls, hub_theme):
    _ensure_app()
    invalidate_idle_backdrop_cache()
    skin = cls(scale=0.5)
    skin.timer.stop()
    skin.album_pixmap = None
    with _hub_theme(hub_theme):
        pm = skin.grab()
        assert not pm.isNull()
        assert pm.width() > 0 and pm.height() > 0
    skin.deleteLater()


def test_idle_drift_throttled_to_20_fps_and_stops_when_cover_present():
    _ensure_app()
    skin = VinylMusicSkin(scale=0.5)
    skin.timer.stop()
    skin.album_pixmap = None
    skin.is_playing = False

    with mock.patch("app.widgets.music.skins.base_skin.animations_enabled", return_value=True):
        assert skin._idle_drift_tick(10.0) is False  # inicializa referência
        assert skin._idle_drift_tick(10.0 + IDLE_DRIFT_INTERVAL * 0.5) is False
        assert skin._idle_drift_tick(10.0 + IDLE_DRIFT_INTERVAL + 0.001) is True
        assert skin._idle_phase_sec > 0.0

        # Tocando SEM capa (ex.: YouTube sem thumbnail): os orbes continuam orbitando!
        skin.is_playing = True
        assert skin._idle_drift_tick(11.0) is True

        # Com capa de álbum presente: o fundo ocioso sai de cena e não pede quadros extras
        from PySide6.QtGui import QColor, QPixmap
        pm = QPixmap(64, 64)
        pm.fill(QColor("#224466"))
        skin.album_pixmap = pm
        assert skin._idle_drift_tick(12.0) is False
    skin.deleteLater()


@pytest.mark.parametrize("cls", [VinylMusicSkin, FullCoverSkin, RippleSkin])
def test_idle_to_cover_transition_never_flashes_blue_palette(cls):
    _ensure_app()
    from PySide6.QtCore import QBuffer, QIODevice
    from app.core.colorimetry import get_default_palette, palettes_are_close

    skin = cls(scale=0.5)
    skin.show()          # a onda só roda com o widget na tela (fora dela, a capa entra direto)
    skin.timer.stop()
    assert skin._uses_idle_backdrop() is True
    assert skin._idle_trans_p == pytest.approx(0.0)

    # Cria uma capa vermelha vibrante em bytes PNG
    cover = QImage(64, 64, QImage.Format.Format_ARGB32)
    cover.fill(0xFFD62828)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    cover.save(buf, "PNG")
    thumb_bytes = bytes(buf.data())

    with mock.patch("app.widgets.music.skins.base_skin.animations_enabled", return_value=True), \
            _hub_theme(THEME_LIGHT):
        assert skin._update_and_cache_cover(thumb_bytes) is True
        # current_palette deve saltar direto para a paleta da capa (nunca interpolar do azul)
        assert palettes_are_close(skin.current_palette, skin.target_palette)
        assert not palettes_are_close(skin.current_palette, get_default_palette())
        # Onda de origem começa em 0.0 (Dot-Matrix Dual Aura) e expande até 1.0 (capa)
        assert skin._idle_trans_active is True
        assert skin._idle_trans_p == pytest.approx(0.0)

        # Meio da onda (~0.40): texto oculto (Hide & Reveal) para trocar a cor sem conflito
        skin._idle_trans_p = 0.40
        p, ta, _dy, _show, dark_ink = skin._idle_wave_state()
        assert ta == pytest.approx(0.0)
        assert dark_ink is False

        # Durante a metade da capa (~0.70): tinta branca (nunca preta sobre capa escura)
        skin._idle_trans_p = 0.70
        p, ta, _dy, show_cover, dark_ink = skin._idle_wave_state()
        assert show_cover is True
        assert dark_ink is False
        assert ta > 0.0
        assert not skin.grab().isNull()

        # Avança até o fim da onda
        for _ in range(40):
            skin._idle_blend_tick(1.0 / 60.0)
        assert skin._idle_trans_p == pytest.approx(1.0)
        assert skin._idle_trans_active is False
    skin.close()
    skin.deleteLater()


@pytest.mark.parametrize("cls", [RippleSkin, FullCoverSkin])
def test_coverless_video_to_idle_keeps_light_backdrop_without_dark_rings(cls):
    """Fechar um vídeo sem capa (sem cover -> sem cover) nunca deve pintar anéis/vinheta escuros."""
    _ensure_app()
    skin = cls(scale=0.5)
    skin.timer.stop()
    with mock.patch("app.widgets.music.skins.base_skin.animations_enabled", return_value=True), \
            _hub_theme(THEME_LIGHT):
        # 1a sincronização: vídeo local sem capa
        skin.on_media_updated("local_video", "Artista desconhecido", True, 5.0, 20.0, b"")
        # Fecha o player -> volta a Nenhuma mídia ativa (também sem capa)
        skin.on_media_updated("Nenhuma mídia ativa", "O que vamos ouvir hoje?", False, 0.0, 0.0, b"")
        if skin._motion.busy:
            skin._motion.p = 0.5
        img = skin.grab().toImage()
        # Canto superior direito DENTRO do cartão (fora da art_margin) deve continuar claro
        m = int(skin.art_margin)
        c = img.pixelColor(img.width() - m - 30, m + 30)
        lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        assert lum > 190, f"esperava fundo claro, veio lum={lum:.1f} ({c.name()})"
    skin.deleteLater()
