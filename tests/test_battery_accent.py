"""Baterias: "Seguir cor de destaque" pinta o anel na cor do app; desligado (padrão), o anel continua verde."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.widgets.battery import battery_card, battery_controller
from app.widgets.battery.card_painter import LOW_RED, PALETTES, THEME_DARK, THEME_LIGHT, paint_battery_card
from app.widgets.battery.specs import mock_state


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


def _colors(theme: str, accent=None) -> set[str]:
    state = mock_state()
    w, h = state.card_size()
    img = QImage(int(w), int(h), QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    paint_battery_card(p, QRectF(0, 0, w, h), state, theme=theme, accent=accent)
    p.end()
    return {img.pixelColor(x, y).name() for x in range(img.width()) for y in range(img.height())
            if img.pixelColor(x, y).alpha() == 255}


@pytest.mark.parametrize("theme", [THEME_DARK, THEME_LIGHT])
def test_ring_is_green_by_default_and_accent_when_following(qapp, theme):
    green = PALETTES[theme].ok.name()
    assert green in _colors(theme)
    amber = PALETTES[theme].low.name()
    assert amber in _colors(theme)          # padrão: bateria fraca em âmbar
    with_accent = _colors(theme, QColor("#3366FF"))
    assert "#3366ff" in with_accent
    assert green not in with_accent
    assert LOW_RED[theme] in with_accent    # seguindo o destaque: bateria fraca em vermelho
    assert amber not in with_accent


def test_card_accent_reads_option(qapp, monkeypatch):
    opts = {"follow_accent": False}
    monkeypatch.setattr(battery_card.config_manager, "get_battery", lambda k, d=None: opts.get(k, d))
    assert battery_card.card_accent() is None   # padrão: verde
    opts["follow_accent"] = True
    battery_card.invalidate_card_theme()
    accent = battery_card.card_accent()
    assert accent is not None and accent.isValid()


def _fake_controller(saved: dict):
    calls = []
    skin = SimpleNamespace(begin_accent_transition=lambda *a, **k: calls.append("wave"),
                           update=lambda: calls.append("update"))
    emitted = []
    ctrl = SimpleNamespace(skin=skin, ring_color_changed=SimpleNamespace(emit=lambda: emitted.append(True)))
    return ctrl, calls, emitted


def test_toggle_waves_saves_and_notifies(qapp, monkeypatch):
    saved = {"follow_accent": False}
    monkeypatch.setattr(battery_controller.config_manager, "get_battery", lambda k, d=None: saved.get(k, d))
    monkeypatch.setattr(battery_controller.config_manager, "set_battery", lambda k, v: saved.__setitem__(k, v))
    ctrl, calls, emitted = _fake_controller(saved)

    battery_controller.BatteryWidgetController.set_follow_accent(ctrl, True)
    assert saved["follow_accent"] is True
    assert calls[0] == "wave"   # onda diagonal nos anéis, sem crossfade transparente do cartão
    assert emitted == [True]    # a miniatura do Hub repinta

    calls.clear()
    battery_controller.BatteryWidgetController.set_follow_accent(ctrl, True)   # repetido: nada a fazer
    assert calls == []


def test_diagonal_wave_is_380ms_staggered_and_opaque(qapp):
    from app.widgets.battery.card_painter import _cell_wave, ring_colors
    from app.widgets.battery.card_state import ACCENT_WAVE_S

    assert ACCENT_WAVE_S == pytest.approx(0.380)

    # Topo-esquerdo (0,0) avança antes do canto inferior direito (2,1)
    e_tl, b_tl = _cell_wave(0.35, 0, 0, 3, 2)
    e_br, b_br = _cell_wave(0.35, 2, 1, 3, 2)
    assert e_tl > e_br
    assert b_tl > 1.0

    # Estado avança por 380 ms e assenta em 1.0 sem ficar transparente no meio
    state = mock_state()
    state.animated = True
    old_ok, old_low = ring_colors(THEME_DARK, None)
    state.start_accent_wave(old_ok, old_low)
    assert state.accent_t == 0.0
    assert state.busy() is True

    # Meio da onda (~190 ms): cartão continua 100% opaco
    for _ in range(4):
        state.step(0.0475)
    assert 0.45 < state.accent_t < 0.55
    w, h = state.card_size()
    img = QImage(int(w), int(h), QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    paint_battery_card(p, QRectF(0, 0, w, h), state, theme=THEME_DARK, accent=QColor("#FFA336"))
    p.end()
    assert img.pixelColor(int(w // 2), int(h // 2)).alpha() == 255

    # Restante da onda assenta completamente
    for _ in range(6):
        state.step(0.05)
    assert state.accent_t == 1.0
    assert state.accent_from is None
