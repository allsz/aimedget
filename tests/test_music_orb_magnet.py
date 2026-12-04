"""Orbes puxados pelo mouse ("Spotlight"): vêm, encolhem, assentam, voltam; sem animações, nada se move."""

from unittest import mock

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.hub.theme import THEME_DARK, THEME_LIGHT
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.idle_backdrop import render_idle_dot_dual_aura
from app.widgets.music.skins.orb_magnet import OrbMagnet
from app.widgets.music.skins.ripple_skin import RippleSkin
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin

DT = 1 / 60
ANIM = "app.widgets.music.skins.base_skin.animations_enabled"


def _run(mag, cursor, seconds):
    out = []
    for _ in range(round(seconds / DT)):
        mag.step(cursor, DT)
        out.append(mag.m)
    return out


def test_it_animates_reaches_on_time_and_never_bounces():
    mag = OrbMagnet()
    ms = _run(mag, (800.0, 270.0), 0.6)
    assert 0.0 < ms[0] < 0.1 and 0.88 < ms[-1] < 1.0
    assert all(b >= a for a, b in zip(ms, ms[1:]))
    _run(mag, (800.0, 270.0), 1.0)
    assert mag.m == 1.0
    back = _run(mag, None, 1.2)
    assert all(b <= a for a, b in zip(back, back[1:])) and 0.0 < back[-1] < 0.12
    _run(mag, None, 2.0)
    assert mag.state() is None


def test_a_still_mouse_stops_asking_for_frames():
    mag = OrbMagnet()
    _run(mag, (400.0, 200.0), 3.0)
    assert mag.step((400.0, 200.0), DT) is False
    assert mag.step((500.0, 200.0), DT) is True
    _run(mag, None, 4.0)
    assert mag.step(None, DT) is False


def test_coming_back_midway_does_not_jump():
    mag = OrbMagnet()
    _run(mag, (100.0, 100.0), 2.0)
    _run(mag, None, 0.2)
    mag.step((900.0, 500.0), DT)
    assert mag.x < 200.0


@pytest.mark.parametrize("theme", [THEME_LIGHT, THEME_DARK])
def test_the_orbs_are_drawn_at_the_mouse(theme):
    _app = QApplication.instance() or QApplication([])

    def shot(magnet):
        img = QImage(960, 540, QImage.Format.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        render_idle_dot_dual_aura(p, QRectF(0, 0, 960, 540), hub=theme, magnet=magnet)
        p.end()
        return img

    # começo sem salto; puxado por inteiro, a imagem muda de verdade perto do mouse
    rest, start, pulled = shot(None), shot((480, 60, 1e-6)), shot((480.0, 60.0, 1.0))
    diff = [abs(rest.pixelColor(x, y).red() - start.pixelColor(x, y).red())
            for x in range(0, 960, 40) for y in range(0, 540, 40)]
    assert max(diff) <= 2
    a, b = rest.pixelColor(480, 130), pulled.pixelColor(480, 130)
    assert abs(a.red() - b.red()) + abs(a.green() - b.green()) + abs(a.blue() - b.blue()) > 20


@pytest.mark.parametrize("cls", [VinylMusicSkin, FullCoverSkin, RippleSkin])
def test_skin_follows_the_mouse_only_with_animations_and_no_cover(cls):
    _app = QApplication.instance() or QApplication([])
    skin = cls(scale=0.5)
    skin.timer.stop()
    with mock.patch.object(skin, "mapFromGlobal", side_effect=lambda _p: skin.rect().center()):
        assert skin._orb_cursor() is None            # mouse fora
        skin._hovered = True
        x, y = skin._orb_cursor()
        assert abs(x - skin.canvas_w / 2) < 4 and abs(y - skin.canvas_h / 2) < 4
        with mock.patch(ANIM, return_value=False):
            assert skin._orb_magnet_tick(DT) is False
            assert skin._orb_magnet.state() is None
        with mock.patch(ANIM, return_value=True):
            assert skin._orb_magnet_tick(DT) is True
        assert not skin.grab().isNull()
    with mock.patch.object(skin, "mapFromGlobal", side_effect=lambda _p: skin.rect().topLeft()):
        if skin.art_margin:
            assert skin._orb_cursor() is None        # na margem transparente, fora do cartão
    skin.deleteLater()


def test_a_fast_monitor_does_not_ask_for_more_than_about_60_frames():
    _app = QApplication.instance() or QApplication([])
    skin = FullCoverSkin(scale=0.5)
    skin.timer.stop()
    n = [0]
    with mock.patch(ANIM, return_value=True),             mock.patch.object(skin, "_orb_cursor", side_effect=lambda: (n[0] % 900, 200.0)):
        frames = 0
        for n[0] in range(144):
            frames += skin._orb_magnet_tick(1 / 144)
    assert 60 <= frames <= 74
    skin.deleteLater()
