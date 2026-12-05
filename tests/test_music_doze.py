"""Cochilo do relógio do Music: pausado e sem nada animando, a skin não acorda a cada quadro do monitor.

Tocando, o relógio fica na taxa do monitor (o tempo da faixa anda pelo `dt` de cada quadro). Qualquer pedido de quadro
(`update`, que o mouse, a faixa e o tamanho chamam) acorda na hora.
"""
import time

import pytest

from app.core.refresh_rate import refresh_interval_ms
from test_music_carry_over import SKINS, _cover, music  # noqa: F401  (fixture)
from test_vblank_clock import run_loop


def _pause(sk):
    sk.on_media_updated("Midnight Drive", "Neon Harbor", False, 85.0, 243.0, _cover(), "spotify")


def _wait_doze(sk, timeout_s=3.0) -> bool:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline and not sk.is_dozing():
        run_loop(50)
    return sk.is_dozing()


@pytest.mark.parametrize("skin", SKINS)
def test_paused_skin_dozes_and_a_frame_request_wakes_it(music, skin):
    sk = music(skin).skin
    full = refresh_interval_ms(sk)
    _pause(sk)
    assert not sk.is_dozing()                          # a pausa em si pede quadros (agulha, botão)
    assert _wait_doze(sk)
    assert sk.timer.isActive() and sk.timer.interval() == sk.DOZE_MS

    beats = []
    sk.timer.timeout.connect(lambda: beats.append(1))
    run_loop(1000)
    assert len(beats) <= 1000 / sk.DOZE_MS + 1         # ~5 por segundo, não 60

    sk.update()                                        # hover, faixa nova, tamanho... todos passam por aqui
    assert not sk.is_dozing()
    assert sk.timer.interval() == full


@pytest.mark.parametrize("skin", SKINS)
def test_playing_skin_never_dozes(music, skin):
    sk = music(skin).skin
    run_loop(1500)
    assert sk.is_playing
    assert not sk.is_dozing()
    assert sk.timer.interval() == refresh_interval_ms(sk)


def test_hiding_stops_the_clock_and_showing_starts_awake(music):
    sk = music("vinyl").skin
    _pause(sk)
    assert _wait_doze(sk)
    sk.hide()
    assert not sk.timer.isActive()
    sk.show()
    assert sk.timer.isActive() and not sk.is_dozing()
    assert sk.timer.interval() == refresh_interval_ms(sk)


def test_time_keeps_counting_after_waking_to_play(music):
    sk = music("fullcover").skin
    _pause(sk)
    assert _wait_doze(sk)
    sk.on_media_updated("Midnight Drive", "Neon Harbor", True, 85.0, 243.0, _cover(), "spotify")
    assert not sk.is_dozing()
    start = sk.current_time
    run_loop(600)
    assert sk.current_time - start == pytest.approx(0.6, abs=0.15)   # o cochilo não vira atraso nem salto
