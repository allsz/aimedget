"""Relógio no vblank: batidas presas à fase do monitor, timer de reserva e ClockAnimation.

Fora da tela (padrão da suíte) não há vblank de verdade: o relógio lê um monitor falso (`_FakePhase`). A medida no
monitor real está em `test_real_vblank_paces_every_frame` (native).
"""
import sys
import time

import pytest
from PySide6.QtCore import QObject
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from app.core import vblank
from app.core.clock_animation import ClockAnimation
from app.core.frame_clock import FrameTimer, frame_clock, snap_period

P60 = 1 / 60


def _app():
    return QApplication.instance() or QApplication(sys.argv)


def run_loop(ms: int):
    """Espera rodando um laço de eventos de verdade. O QTest.qWait segura o GIL enquanto dorme: a thread do vblank
    não consegue avisar e o relógio fica no timer de reserva (no app, o app.exec() solta o GIL)."""
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _wait_until(cond, timeout_s=1.0):
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline and not cond():
        QTest.qWait(5)
    return cond()


# --- Período efetivo ---

def test_monitor_rate_requests_snap_to_whole_vblanks():
    assert snap_period(0.017, 1 / 60) == pytest.approx(1 / 60)          # 60 Hz: 17 ms = 1 vblank
    assert snap_period(0.033, 1 / 60) == pytest.approx(2 / 60)          # ambiente (33 ms) = 2 vblanks
    assert snap_period(0.007, 1 / 144) == pytest.approx(1 / 144)        # 144 Hz
    assert snap_period(0.004, 1 / 240) == pytest.approx(1 / 240)        # 240 Hz
    assert snap_period(0.017, 1 / 240) == pytest.approx(4 / 240)        # 60 Hz de outro monitor sob 240 Hz
    assert snap_period(0.033, 1 / 144) == 0.033                         # não bate com nenhum múltiplo: conta própria
    assert snap_period(0.008, 1 / 60) == 0.008                          # mais rápido que o monitor: toda batida


# --- Relógio preso a um vblank falso ---

class _FakePhase:
    """Monitor falso: vblanks a cada `period` desde `t0`, no relógio do perf_counter."""

    def __init__(self, period=P60, ok=True):
        self.period, self.ok, self.t0 = period, ok, time.perf_counter()

    def sample(self):
        if not self.ok:
            return None
        return self.t0, self.period, time.perf_counter()


@pytest.fixture
def fake_vblank():
    """Relógio só com os assinantes do teste: animações que outros testes deixaram rodando (widgets ainda abertos)
    ficam de lado e voltam no fim. Elas somavam batidas e tiravam a contagem do lugar na suíte inteira."""
    _app()
    clock = frame_clock()
    saved = (clock._phase, clock._phase_checked, clock._phase_retry_at, clock._vblank_s)
    others, clock._subs = clock._subs, []
    clock._retime()
    phase = _FakePhase()
    clock._phase, clock._phase_checked, clock._phase_retry_at, clock._vblank_s = phase, True, 0.0, 0.0
    yield clock, phase
    clock._phase, clock._phase_checked, clock._phase_retry_at, clock._vblank_s = saved
    clock._vblank_mode = False
    clock._subs.extend(s for s in others if s._active and s not in clock._subs)
    clock._retime()


def test_next_beat_lands_just_after_the_next_vblank():
    # vblanks em 0, 10, 20...; agora 13 ms: próxima batida em 21 ms (vblank 20 + 1 ms)
    assert vblank.next_after(0.013, 0.0, 0.010, 0.001, 0.005) == pytest.approx(0.008)
    # agora 18 ms: o vblank 20 fica a menos de meio período: pula para 30 + 1 (nunca duas no mesmo vblank)
    assert vblank.next_after(0.0185, 0.0, 0.010, 0.001, 0.005) == pytest.approx(0.0125)
    # o "último vblank" do Windows pode estar no futuro: a conta é a mesma
    assert vblank.next_after(0.0, 0.025, 0.010, 0.001, 0.005) == pytest.approx(0.006)


def test_beats_stay_locked_one_per_vblank_and_ambient_every_other(fake_vblank):
    clock, phase = fake_vblank
    owner = QObject()
    fast, ambient = FrameTimer(owner), FrameTimer(owner)
    hits = {"fast": [], "ambient": []}
    fast.timeout.connect(lambda: hits["fast"].append(time.perf_counter()))
    ambient.timeout.connect(lambda: hits["ambient"].append(time.perf_counter()))
    fast.start(17)
    ambient.start(33)
    try:
        run_loop(1100)
        assert clock.vsync_live()
    finally:
        fast.stop()
        ambient.stop()
    f = hits["fast"][5:]
    # cada batida cai logo depois de um vblank do monitor falso (fase), uma por vblank
    phases = [((t - phase.t0) % P60) for t in f]
    assert sum(1 for x in phases if x < 0.006) >= 0.9 * len(phases)
    slots = [int((t - phase.t0) // P60) for t in f]
    assert len(set(slots)) == len(slots)                          # nunca duas no mesmo vblank
    assert 50 <= len(hits["fast"]) / 1.1 <= 62
    assert 25 <= len(hits["ambient"]) / 1.1 <= 32                 # a cada 2 vblanks


def test_ambient_alone_wakes_every_other_vblank_and_a_faster_one_joins_at_the_next(fake_vblank):
    clock, phase = fake_vblank
    owner = QObject()
    ambient, fast = FrameTimer(owner), FrameTimer(owner)
    hits = {"ambient": [], "fast": []}
    ambient.timeout.connect(lambda: hits["ambient"].append(time.perf_counter()))
    fast.timeout.connect(lambda: hits["fast"].append(time.perf_counter()))
    ambient.start(33)
    try:
        run_loop(200)
        t0 = clock.ticks
        run_loop(1000)
        beats = clock.ticks - t0
        assert clock.vsync_live()
        assert 25 <= beats <= 33                       # 30 por segundo, não 60: vblank sem quadro devido não acorda
        assert 25 <= len(hits["ambient"]) / 1.2 <= 33
        started = time.perf_counter()
        fast.start(17)                                 # entra no meio da espera de 2 vblanks
        run_loop(300)
    finally:
        ambient.stop()
        fast.stop()
    assert hits["fast"][0] - started <= 2 * P60 + 0.006   # um intervalo dele mais a folga do vblank, sem esperar o ambiente
    slots = [int((t - phase.t0) // P60) for t in hits["fast"][1:]]
    assert len(set(slots)) == len(slots)


def test_falls_back_to_the_timer_when_the_phase_is_unreadable(fake_vblank):
    clock, phase = fake_vblank
    phase.ok = False
    owner = QObject()
    t = FrameTimer(owner)
    hits = []
    t.timeout.connect(lambda: hits.append(1))
    t.start(17)
    try:
        run_loop(300)
        assert not clock.vsync_live()
        assert len(hits) >= 10                                     # a animação continua no timer
    finally:
        t.stop()


def test_faster_than_the_monitor_stays_on_the_timer(fake_vblank):
    clock, _phase = fake_vblank
    owner = QObject()
    t = FrameTimer(owner)
    t.start(7)                     # 144 Hz pedidos com o monitor principal a 60: outro monitor, mais rápido
    try:
        assert not clock.vsync_live() and clock._timer.interval() == 7
    finally:
        t.stop()


def test_idle_clock_stops(fake_vblank):
    clock, _phase = fake_vblank
    owner = QObject()
    t = FrameTimer(owner)
    t.start(17)
    run_loop(60)
    t.stop()
    if clock.active_count() == 0:
        assert not clock.is_running() and not clock.vsync_live()


def test_real_phase_reads_the_windows_clock():
    if sys.platform != "win32":
        pytest.skip("só no Windows")
    sample = vblank.VBlankPhase().sample()
    assert sample is not None
    _vb, period, _now = sample
    assert 0.002 <= period <= 0.05


# --- ClockAnimation ---

def test_clock_animation_runs_eased_to_the_end_and_finishes_once():
    _app()
    anim = ClockAnimation()
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setDuration(120)
    values, done = [], []
    anim.valueChanged.connect(values.append)
    anim.finished.connect(lambda: done.append(1))
    anim.start()
    assert values == [0.0] and anim.state() == anim.State.Running   # como o Qt: o valor inicial sai no start
    assert _wait_until(lambda: done, 1.0)
    assert done == [1] and values[-1] == 1.0 and anim.state() == anim.State.Stopped
    assert len(values) >= 4                                          # animou, não pulou
    assert values == sorted(values)


def test_clock_animation_pause_resume_set_time_and_stop():
    _app()
    anim = ClockAnimation()
    anim.setStartValue(10)
    anim.setEndValue(20)
    anim.setDuration(1000)
    done = []
    anim.finished.connect(lambda: done.append(1))
    anim.start()
    anim.pause()
    anim.setCurrentTime(500)
    assert anim.state() == anim.State.Paused and anim.currentValue() == 15   # int continua int
    QTest.qWait(40)
    assert anim.currentValue() == 15                                         # pausada não anda
    anim.resume()
    assert anim.state() == anim.State.Running
    anim.setCurrentTime(anim.duration())                                     # pular ao fim termina
    assert done == [1] and anim.currentValue() == 20 and anim.state() == anim.State.Stopped
    anim.start()
    anim.stop()
    QTest.qWait(40)
    assert done == [1]                                                       # stop não emite finished


def test_clock_animation_zero_duration_and_colors():
    _app()
    anim = ClockAnimation()
    anim.setStartValue(QColor("#000000"))
    anim.setEndValue(QColor("#ffffff"))
    anim.setDuration(100)
    anim.start()
    anim.pause()
    anim.setCurrentTime(50)
    assert 120 <= anim.currentValue().red() <= 135
    done = []
    anim.finished.connect(lambda: done.append(1))
    anim.setDuration(0)
    anim.start()
    assert done == [1] and anim.currentValue() == QColor("#ffffff")


# --- Na tela ---

@pytest.mark.native
def test_real_vblank_paces_every_frame():
    """No monitor de verdade, uma animação na taxa do monitor recebe um quadro a cada vblank, sem tropeço."""
    from app.core.refresh_rate import refresh_interval_ms
    from test_frame_clock import _quiet_stage

    _app()
    _quiet_stage()
    w = QWidget()
    w.resize(120, 60)
    w.show()
    QTest.qWait(100)
    clock = frame_clock()
    t = FrameTimer(w)
    hits = []
    t.timeout.connect(lambda: (hits.append(time.perf_counter()), w.update()))
    t.start(refresh_interval_ms(w))
    try:
        run_loop(1200)
        assert clock.vsync_live()
        period = clock._vblank_s
        gaps = [b - a for a, b in zip(hits[10:], hits[11:])]
        steady = sum(1 for g in gaps if abs(g - period) < period * 0.35)
        assert steady / len(gaps) >= 0.95, (period, sorted(gaps)[-5:])
    finally:
        t.stop()
        w.hide()
