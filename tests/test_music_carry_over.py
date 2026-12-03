"""Troca de skin do Music no efeito "Mola": "Carry over" (app/widgets/music/skins/carry_over.py)."""

import os
import sys
import time
from unittest import mock

import pytest
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.config_manager import config_manager
from app.widgets.music.skins import carry_over

SKINS = ("vinyl", "fullcover", "ripple", "capa_empilhada")
SHAPES = {"card_shape_vinyl": (500.0, 728.0), "card_shape_fullcover": (870.0, 620.0),
          "card_shape_ripple": (610.0, 618.0), "card_shape_stacked": (480.0, 663.0)}
TOGGLES = ("app.core.widget_animator.animations_enabled", "app.widgets.music.music_controller.animations_enabled",
           "app.widgets.music.skins.base_skin.animations_enabled")


class _Worker(QObject):
    media_updated = Signal(str, str, bool, float, float, object, str)
    _last_is_playing = False
    _last_title = ""

    def send_command(self, *a):
        pass


def _cover() -> bytes:
    img = QImage(300, 300, QImage.Format.Format_RGB32)
    img.fill(QColor("#c04a6a"))
    p = QPainter(img)
    p.fillRect(0, 0, 150, 150, QColor("#ffd27a"))
    p.end()
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(data)


@pytest.fixture
def music(tmp_path):
    from app.widgets.music.music_controller import MusicWidgetController
    QApplication.instance() or QApplication(sys.argv)
    cfg = (config_manager.config_path, config_manager._data)
    config_manager.config_path = os.path.join(str(tmp_path), "cfg.json")
    config_manager._data = config_manager._default_config()
    config_manager.set_skin_switch_effect("morph")
    for key, shape in SHAPES.items():
        config_manager.set_music_card_shape(shape, key)
    state = {"anim": True}
    patches = [mock.patch(p, lambda: state["anim"]) for p in TOGGLES]
    for p in patches:
        p.start()
    made = []

    def make(skin="fullcover", cover=True):
        config_manager.set_music_scale(0.45)
        ctrl = MusicWidgetController(skin_name=skin, media_worker=_Worker())
        made.append(ctrl)
        if cover:
            ctrl.skin.on_media_updated("Midnight Drive", "Neon Harbor", True, 85.0, 243.0, _cover(), "spotify")
            ctrl.skin.skip_entrance()
        ctrl.skin.move_card_to(60, 60)
        ctrl.skin.show()
        QTest.qWait(30)
        return ctrl

    make.state = state
    yield make
    for p in patches:
        p.stop()
    for ctrl in made:
        try:
            overlay = getattr(ctrl.skin, "_skin_switch_overlay", None)
            if overlay is not None:
                overlay.finish()
            ctrl.skin.close()
        except RuntimeError:
            pass
    config_manager.config_path, config_manager._data = cfg


def _start(ctrl, skin):
    """Troca de skin com o efeito já na tela e o relógio parado (o teste anda o tempo)."""
    ctrl.set_skin(skin)
    overlay = ctrl.skin._skin_switch_overlay
    overlay._timer.stop()
    overlay.grab()
    overlay._tick()
    return overlay


def _frame(overlay) -> QImage:
    img = QImage(overlay.size(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.translate(-overlay.pos())
    overlay.scene.paint(p)
    p.end()
    return img


@pytest.mark.parametrize("a", SKINS)
@pytest.mark.parametrize("b", SKINS)
def test_every_pair_carries_over_and_stays_solid(music, a, b):
    if a == b:
        return
    ctrl = music(a)
    overlay = _start(ctrl, b)
    scene = overlay.scene
    assert isinstance(scene, carry_over.CarryScene)
    assert scene.old.cover is not None and scene.new.cover is not None      # a capa voa
    assert set(scene.old.pieces) == set(scene.new.pieces) == set(carry_over.PIECES)
    frames = []
    for i in range(1, 20):
        scene.step(i / 20)
        card = scene._card()
        img = _frame(overlay)
        ox, oy = card.x() - overlay.x(), card.y() - overlay.y()
        for fx, fy in ((0.5, 0.5), (0.15, 0.5), (0.85, 0.5), (0.5, 0.9), (0.5, 0.1)):
            assert img.pixelColor(int(ox + card.width() * fx), int(oy + card.height() * fy)).alpha() > 250, (i, fx, fy)
        frames.append(img)
    assert sum(1 for x, y in zip(frames, frames[1:]) if x != y) > 10         # anda de verdade, quadro a quadro


def test_size_and_pieces_move_together_and_it_ends_clean(music):
    ctrl = music("fullcover")
    overlay = _start(ctrl, "vinyl")
    new = ctrl.skin
    assert not new.timer.isActive() and not new.updatesEnabled() and new.windowOpacity() == 0.0
    assert new.is_shape_animating()
    sizes = []
    for i in range(0, 21):
        overlay.scene.step(i / 20)
        sizes.append(new.card_shape()[0])
    assert sizes[0] == pytest.approx(870.0, abs=2.0) and sizes[-1] == pytest.approx(500.0, abs=0.5)
    assert len({round(s) for s in sizes}) > 8
    overlay.finish()
    assert new.card_shape() == pytest.approx(SHAPES["card_shape_vinyl"])
    assert new.timer.isActive() and new.updatesEnabled() and new.windowOpacity() == 1.0
    assert new._skin_switch_overlay is None and not new.is_shape_animating()
    assert config_manager.get_music_card_shape("card_shape_vinyl") == SHAPES["card_shape_vinyl"]   # nada regravado


def test_last_frame_equals_the_real_skin(music):
    ctrl = music("vinyl")
    overlay = _start(ctrl, "capa_empilhada")
    overlay.scene.step(1.0)
    last = _frame(overlay)
    card = overlay.scene._card()
    overlay.finish()
    new = ctrl.skin
    real = new.grab().toImage()
    r = new.card_rect()
    ox, oy = card.x() - overlay.x(), card.y() - overlay.y()
    for fx in (0.2, 0.4, 0.6, 0.8):
        for fy in (0.2, 0.45, 0.7):
            x = last.pixelColor(int(ox + r.width() * fx), int(oy + r.height() * fy))
            y = real.pixelColor(int(r.x() + r.width() * fx), int(r.y() + r.height() * fy))
            assert max(abs(x.red() - y.red()), abs(x.green() - y.green()), abs(x.blue() - y.blue())) < 12


def test_the_skin_paints_whole_again_after_the_photos(music):
    ctrl = music("ripple")
    skin = ctrl.skin
    skin.timer.stop()
    before = skin.grab().toImage()
    look = carry_over.Look.shoot(skin, True)
    assert skin._carry_part is None and skin._carry_cover is False
    assert skin.grab().toImage() == before
    assert set(look.sheets) == set(carry_over.SHEETS)


def test_without_cover_the_other_pieces_still_fly(music):
    ctrl = music("fullcover", cover=False)
    overlay = _start(ctrl, "ripple")
    assert isinstance(overlay.scene, carry_over.CarryScene)
    assert overlay.scene.old.cover is None
    overlay.scene.step(0.4)
    _frame(overlay)


def test_switching_again_midway_settles_the_first_one(music):
    ctrl = music("fullcover")
    first = _start(ctrl, "vinyl")
    middle = ctrl.skin
    first.scene.step(0.3)
    second = _start(ctrl, "ripple")
    assert first._on_done is None
    assert middle.card_shape() == pytest.approx(SHAPES["card_shape_vinyl"])
    assert isinstance(second.scene, carry_over.CarryScene)
    second.finish()
    assert ctrl.skin.card_shape() == pytest.approx(SHAPES["card_shape_ripple"])


def test_other_effects_keep_their_own_animation(music):
    config_manager.set_skin_switch_effect("rise")
    ctrl = music("fullcover")
    ctrl.set_skin("ripple")
    assert ctrl.skin._skin_switch_overlay.scene is None


def test_pinned_music_carries_over_on_the_desktop_layer(music):
    ctrl = music("fullcover")
    ctrl.skin.desktop_mode_target = lambda: True
    overlay = _start(ctrl, "ripple")
    assert overlay.pinned and isinstance(overlay.scene, carry_over.CarryScene)


def test_without_windows_animations_it_is_instant(music):
    ctrl = music("fullcover")
    music.state["anim"] = False
    ctrl.set_skin("vinyl")
    assert getattr(ctrl.skin, "_skin_switch_overlay", None) is None
    assert ctrl.skin.card_shape() == pytest.approx(SHAPES["card_shape_vinyl"])
    assert ctrl.skin.windowOpacity() == 1.0


def test_vinyl_needle_comes_down_after_the_record_arrives(music):
    ctrl = music("fullcover")
    overlay = _start(ctrl, "vinyl")
    skin = ctrl.skin
    t0 = skin.arm_anim_start
    time.sleep(0.05)
    overlay.finish()
    assert skin.arm_anim_start >= t0 + 0.04      # o tempo parado não conta: o braço não pula
