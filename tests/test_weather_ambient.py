"""Modo ambiente adaptável do Clima: o cartão parado só redesenha quando algo andou o bastante para se ver.

O movimento é função do tempo (sky_painter, card_painter), então menos quadros não mudam onde as coisas estão: o que
se testa aqui é a taxa escolhida para cada cena, o teto de AMBIENT_STEP_PX por quadro e que ela cai em vblanks
inteiros.
"""
import math
import sys
from unittest import mock

import pytest
from PySide6.QtWidgets import QApplication

from app.core.frame_clock import snap_period
from app.ui_components import floating_card as fc
from app.ui_components.floating_card import AMBIENT_FRAME_MS, AMBIENT_MAX_MS, AMBIENT_STEP_PX, ambient_interval_ms
from app.widgets.weather import conditions as cond
from app.widgets.weather import font_skins
from app.widgets.weather import motion as mo
from app.widgets.weather.card_painter import ICON_SIZE, ambient_speed
from app.widgets.weather.card_state import CardState
from app.widgets.weather.sky_painter import sky_speed
from test_vblank_clock import run_loop


def _app():
    return QApplication.instance() or QApplication(sys.argv)


def _state(condition: str) -> CardState:
    st = CardState(animated=True)
    st.sky.current = condition
    st.icon.current = cond.scene_for(condition).icon
    return st


@pytest.fixture
def hz():
    rate = {"hz": 60.0}
    with mock.patch.object(fc, "refresh_hz", lambda _w=None: rate["hz"]):
        yield rate


# --- A conta ---

@pytest.mark.parametrize("rate", [60.0, 75.0, 120.0, 144.0, 165.0, 240.0])
def test_interval_never_lets_anything_move_more_than_the_step_and_lands_on_whole_vblanks(hz, rate):
    hz["hz"] = rate
    for speed in (0.0, 0.5, 2.0, 3.5, 5.0, 7.0, 9.0, 10.5, 12.0):
        ms = ambient_interval_ms(None, speed)
        assert AMBIENT_FRAME_MS <= ms <= AMBIENT_MAX_MS
        if ms > AMBIENT_FRAME_MS:
            assert speed * ms / 1000.0 <= AMBIENT_STEP_PX + 1e-9 or speed == 0.0
            period = 1.0 / rate
            assert snap_period(ms / 1000.0, period) == pytest.approx(round(ms / 1000.0 / period) * period)


def test_fast_or_unknown_motion_keeps_the_old_ambient_rate(hz):
    assert ambient_interval_ms(None, math.inf) == AMBIENT_FRAME_MS
    assert ambient_interval_ms(None, 40.0) == AMBIENT_FRAME_MS
    assert ambient_interval_ms(None, 0.0) == 100   # nada anda: o mais lento, 6 vblanks a 60 Hz


# --- As cenas ---

def test_particles_flash_fog_and_icon_drops_stay_at_full_ambient(hz):
    for c in (cond.LIGHT_RAIN, cond.HEAVY_RAIN, cond.SNOW, cond.THUNDERSTORM, cond.FOG):
        assert ambient_interval_ms(None, ambient_speed(_state(c))) == AMBIENT_FRAME_MS, c


def test_clear_and_cloudy_skies_draw_fewer_frames(hz):
    assert ambient_interval_ms(None, ambient_speed(_state(cond.SUNNY))) == 67           # sol girando: 4 vblanks
    assert ambient_interval_ms(None, ambient_speed(_state(cond.CLOUDY))) == 83          # manchas e nuvem: 5
    assert ambient_interval_ms(None, ambient_speed(_state(cond.CLEAR_NIGHT))) == 100    # lua e estrelas: 6


def test_sun_speed_is_the_tip_of_the_rays():
    assert ambient_speed(_state(cond.SUNNY)) == pytest.approx(math.pi * ICON_SIZE / mo.SPIN_DUR)


def test_blob_speed_bounds_the_real_drift():
    """A estimativa cobre o movimento de verdade: o centro da mancha, medido em passos de 10 ms, nunca passa dela."""
    for c in (cond.SUNNY, cond.CLOUDY, cond.PARTLY_CLOUDY):
        scene = cond.scene_for(c)
        bound = sky_speed(scene)
        for b in scene.blobs:
            prev = None
            for i in range(0, 3400):
                t = i * 0.01
                d = mo.alternate(t, mo.DRIFT_DUR * b.slow, mo.EASE_IN_OUT, reverse=b.reverse)
                pos = (mo.DRIFT_DISTANCE * d, -0.6 * mo.DRIFT_DISTANCE * d)
                if prev is not None:
                    assert math.dist(pos, prev) / 0.01 <= bound + 1e-6
                prev = pos


# --- O widget ---

def _card(condition: str, skin: str = font_skins.DEFAULT_SKIN, scale: float = 1.0):
    from app.widgets.weather.weather_card import WeatherCard
    _app()
    w = WeatherCard(scale=scale)
    w.state.skin_id = skin
    w.state.sky.current = condition
    w.state.icon.current = cond.scene_for(condition).icon
    return w


def test_card_picks_the_rate_of_its_scene_and_full_rate_while_busy(hz):
    w = _card(cond.SUNNY)
    try:
        w.show()
        run_loop(500)   # a entrada (busy) termina
        assert w._clock.isActive() and w._clock.interval() == 67
        w.state.sky.current = cond.HEAVY_RAIN
        w.state.icon.current = "rain"
        w._set_frame_interval()
        assert w._clock.interval() == AMBIENT_FRAME_MS
        with mock.patch.object(type(w), "_card_is_busy", lambda self, now: True):
            w._set_frame_interval()
            assert w._clock.interval() < AMBIENT_FRAME_MS     # em transição: taxa do monitor
    finally:
        w.close()


def test_midnight_and_nothing_dot_keep_the_old_ambient_rate(hz):
    for skin in (font_skins.MIDNIGHT_SKIN, font_skins.NOTHING_DOT_SKIN):
        w = _card(cond.SUNNY, skin)
        try:
            assert w._ambient_interval_ms() == AMBIENT_FRAME_MS
        finally:
            w.close()


def test_bigger_card_on_a_denser_screen_asks_more_frames(hz):
    small, big = _card(cond.SUNNY, scale=1.0), _card(cond.SUNNY, scale=1.5)
    try:
        with mock.patch.object(type(big), "devicePixelRatioF", lambda self: 1.25):
            assert big._ambient_interval_ms() < small._ambient_interval_ms()
    finally:
        small.close()
        big.close()


def test_sunny_card_draws_about_fifteen_frames_a_second(hz):
    w = _card(cond.SUNNY)
    frames = []
    try:
        w.show()
        run_loop(500)
        w._clock.timeout.connect(lambda: frames.append(1))
        run_loop(1000)
    finally:
        w.close()
    assert 11 <= len(frames) <= 17
