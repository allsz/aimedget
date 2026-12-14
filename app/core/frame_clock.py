"""
Relógio de quadros compartilhado do app.

Antes, cada animação (cartões, skins, molas do Hub, onda de fixar, alinhador...) tinha o próprio QTimer de ~16 ms:
com vários widgets animando, o processo acordava N vezes por quadro, em fases diferentes, e cada janela pintava num
giro diferente do laço de eventos. Agora existe UM relógio: todas as animações avançam no mesmo giro (mesma fase,
um acordar por quadro) e ele para sozinho quando ninguém anima.

`FrameTimer` é um substituto direto do pedaço do QTimer que os laços de animação usam (`timeout`, `start([ms])`,
`stop`, `isActive`, `interval`, `setInterval`, `setTimerType`): trocar `QTimer(self)` por `FrameTimer(self)` basta.
Cada assinante mantém o próprio ritmo (ex.: 33 ms do modo ambiente ao lado de 7 ms de um monitor de 144 Hz): o
relógio bate no menor intervalo pedido e cada um é chamado no seu, com o atraso acumulado compensado (a média fica
exata mesmo quando os ritmos não se dividem).

**Batida no vblank** (`app/core/vblank.py`): na tela do Windows, o relógio bate logo depois do vblank do monitor
(a fase vem do Windows a cada quadro), não num timer solto, e só nos vblanks em que alguém tem quadro. Um assinante que pediu "a taxa do monitor"
(`refresh_interval_ms`, ou um múltiplo dela) é chamado a cada vblank (ou a cada N) sem escorregar de fase; os outros
seguem a conta de atraso de sempre. Sem a fase (leitura falhou) ou com alguém pedindo mais quadros do que o monitor
principal dá (animação num monitor mais rápido), é o timer, como antes; também fora da tela (testes "offscreen") e
com `AIMEDGET_VSYNC=0`.

Não serve para atrasos únicos, consultas periódicas ou debounce: esses continuam com QTimer.
"""

from __future__ import annotations

import math
import os
import time
from typing import List, Optional

from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication

try:
    from shiboken6 import isValid as _is_valid
except Exception:  # pragma: no cover
    def _is_valid(obj) -> bool:
        return obj is not None


DEFAULT_INTERVAL_MS = 16
SNAP_TOLERANCE_S = 0.001   # um intervalo a menos de 1 ms de N períodos do monitor é "a taxa do monitor" (17 ≈ 16,67)
VBLANK_OFFSET_S = 0.001    # a batida vem 1 ms depois do vblank (o timer do Windows varia ~1 ms: nunca antes dele)
MIN_AHEAD = 0.5            # a próxima batida fica pelo menos meio período à frente (nunca duas no mesmo vblank)
FASTER_THAN_MONITOR = 0.75 # pedido abaixo de 3/4 do período do monitor principal: está num monitor mais rápido
PHASE_RETRY_S = 1.0        # leitura da fase falhou: timer por 1 s, depois tenta de novo
RESCHEDULE_TOLERANCE_S = 0.0005   # batida já marcada até 0,5 ms depois da nova conta: é a mesma, não remarca


def vsync_supported() -> bool:
    """Batida no vblank só com janelas de verdade do Windows (nos testes "offscreen" não há vblank)."""
    if os.name != "nt" or os.environ.get("AIMEDGET_VSYNC", "1") == "0":
        return False
    app = QCoreApplication.instance()
    return isinstance(app, QGuiApplication) and QGuiApplication.platformName() == "windows"


def snap_period(interval_s: float, vblank_s: float) -> float:
    """O período efetivo de um assinante sob a batida do vblank: N vblanks exatos se ele pediu (quase) isso."""
    if vblank_s <= 0.0:
        return interval_s
    k = max(1, round(interval_s / vblank_s))
    exact = k * vblank_s
    return exact if abs(interval_s - exact) <= SNAP_TOLERANCE_S else interval_s


class FrameClock(QObject):
    """O relógio único. Use `frame_clock()`; os assinantes são `FrameTimer`s ativos."""

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._on_timer)
        self._subs: List["FrameTimer"] = []
        self._ticking = False
        self.ticks = 0   # quantas batidas (para testes/diagnóstico)
        self.vblank_ticks = 0   # quantas delas presas ao vblank
        self._requested = DEFAULT_INTERVAL_MS
        self._phase = None            # VBlankPhase (lida na 1ª vez que alguém anima, se a tela permite)
        self._phase_checked = False
        self._phase_retry_at = 0.0
        self._vblank_mode = False     # batidas presas ao vblank (o timer é de um tiro, marcado a cada quadro)
        self._vblank_s = 0.0          # período do monitor (última leitura)
        self._next_at = 0.0           # perf_counter da batida marcada no modo vblank

    # --- Assinantes ---

    def _base_frame_s(self) -> float:
        if self._vblank_s > 0.0:
            return self._vblank_s
        return DEFAULT_INTERVAL_MS / 1000.0

    def _stagger(self, sub: "FrameTimer"):
        """Espalha assinantes lentos (>= 2 vblanks: 30 Hz, 15 Hz...) em slots distintos para evitar que Weather,
        Battery e Performance repintem juntos no mesmo vblank e estreitem o orçamento do Hub."""
        frame_s = self._base_frame_s()
        if frame_s <= 0.0:
            return
        stride = round((sub._interval / 1000.0) / frame_s)
        if stride < 2:
            return
        peers = []
        for other in self._subs:
            if other is sub or not _is_valid(other) or not other._active:
                continue
            p_other = snap_period(other._interval / 1000.0, frame_s) if self._vblank_s > 0.0 else other._interval / 1000.0
            if round(p_other / frame_s) >= 2:
                peers.append((other._due, p_other))
        if not peers:
            return
        horizon = 12
        base = sub._due
        load = [0] * horizon
        tol = frame_s * 0.45
        for slot in range(horizon):
            t_slot = base + slot * frame_s
            for o_due, o_per in peers:
                rem = (t_slot - o_due) % o_per
                if rem < tol or (o_per - rem) < tol:
                    load[slot] += 1
        best_k = min(range(stride), key=lambda k: sum(load[s] for s in range(k, horizon, stride)))
        if best_k > 0:
            sub._due += best_k * frame_s

    def _attach(self, sub: "FrameTimer"):
        is_new = sub not in self._subs
        if is_new:
            self._subs.append(sub)
            if self._vblank_s <= 0.0:
                self._can_lock(sub._interval)
            self._stagger(sub)
        self._retime()

    def _detach(self, sub: "FrameTimer"):
        try:
            self._subs.remove(sub)
        except ValueError:
            pass
        self._retime()

    def active_count(self) -> int:
        return sum(1 for s in self._subs if _is_valid(s))

    def is_running(self) -> bool:
        return self._timer.isActive()

    def interval(self) -> int:
        """O menor intervalo pedido (ms): o ritmo do relógio sem vblank."""
        return self._requested

    def vsync_live(self) -> bool:
        return self._vblank_mode

    def _retime(self):
        self._subs = [s for s in self._subs if _is_valid(s)]
        if not self._subs:
            self._timer.stop()
            self._vblank_mode = False
            return
        self._requested = iv = max(1, min(s._interval for s in self._subs))
        if self._can_lock(iv):
            if not self._vblank_mode:
                self._timer.stop()
                self._vblank_mode = True
            if not self._ticking:   # no meio da batida, quem marca a próxima é o fim dela
                self._schedule()
            return
        if self._vblank_mode:
            self._vblank_mode = False
            self._timer.stop()
        self._timer.setSingleShot(False)
        if self._timer.interval() != iv:
            self._timer.setInterval(iv)
        if not self._timer.isActive():
            self._timer.start()

    # --- Vblank ---

    def _phase_source(self):
        if not self._phase_checked:
            self._phase_checked = True
            if vsync_supported():
                from app.core.vblank import VBlankPhase
                phase = VBlankPhase()
                if phase.available:
                    self._phase = phase
        return self._phase

    def _can_lock(self, interval_ms: int) -> bool:
        phase = self._phase_source()
        if phase is None or time.perf_counter() < self._phase_retry_at:
            return False
        if self._vblank_s <= 0.0:
            sample = phase.sample()
            if sample is None:
                self._phase_retry_at = time.perf_counter() + PHASE_RETRY_S
                return False
            self._vblank_s = sample[1]
        return interval_ms / 1000.0 >= self._vblank_s * FASTER_THAN_MONITOR

    def _schedule(self):
        """
        Marca a próxima batida para logo depois do vblank em que o primeiro assinante tem quadro: com só o modo
        ambiente (33 ms) ativo, acorda a cada 2 vblanks, não a cada um. Já marcada para antes disso, fica como está
        (um assinante novo e mais apressado adianta a batida; nunca a empurra para depois).
        """
        sample = self._phase.sample() if self._phase is not None else None
        if sample is None:
            self._phase_retry_at = time.perf_counter() + PHASE_RETRY_S
            self._vblank_mode = False
            self._retime()
            return
        vblank, period, now = sample
        self._vblank_s = period
        t = time.perf_counter()
        due = min((s._due for s in self._subs if _is_valid(s) and s._active), default=t)
        wait = max(period * MIN_AHEAD, due - period * 0.5 - t)   # meia batida de folga, a mesma de `_tick`
        from app.core.vblank import next_after
        delay = next_after(now, vblank, period, VBLANK_OFFSET_S, wait)
        at = t + delay
        if self._timer.isActive() and self._next_at <= at + RESCHEDULE_TOLERANCE_S:
            return
        self._next_at = at
        self._timer.setSingleShot(True)
        self._timer.start(max(1, math.ceil(delay * 1000.0)))

    def _on_timer(self):
        self._tick(vblank=self._vblank_mode)   # no fim, `_retime` marca a próxima

    # --- Batida ---

    def _tick(self, vblank: bool = False):
        self.ticks += 1
        if vblank:
            self.vblank_ticks += 1
        now = time.perf_counter()
        frame_s = self._vblank_s if vblank else self._timer.interval() / 1000.0
        slack = frame_s * 0.5   # meia batida
        self._ticking = True
        slow_fired = 0
        try:
            for sub in list(self._subs):
                if not _is_valid(sub) or not sub._active:
                    continue
                if now + slack < sub._due:
                    continue
                period = sub._interval / 1000.0
                if vblank:
                    period = snap_period(period, frame_s)
                sub._due += period
                if sub._due < now - period:   # ficou muito para trás (laço travado): recomeça daqui, sem rajada
                    sub._due = now + period
                if frame_s > 0.0 and round(period / frame_s) >= 2:
                    if slow_fired > 0:
                        # Dois assinantes lentos colidiram (ex.: após 1 quadro atrasado): reescalona o próximo slot
                        self._stagger(sub)
                    slow_fired += 1
                sub.timeout.emit()
        finally:
            self._ticking = False
            self._retime()


_clock: Optional[FrameClock] = None


def frame_clock() -> FrameClock:
    global _clock
    if _clock is None or not _is_valid(_clock):
        _clock = FrameClock(QCoreApplication.instance())
    return _clock


class FrameTimer(QObject):
    """Substituto do QTimer para laços de animação, movido pelo relógio compartilhado."""

    timeout = Signal()

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._interval = DEFAULT_INTERVAL_MS
        self._active = False
        self._due = 0.0

    def setTimerType(self, _type):   # o relógio já é preciso
        pass

    def timerType(self):
        return Qt.TimerType.PreciseTimer   # quem bate é o relógio compartilhado, que é PreciseTimer

    def setInterval(self, ms: int):
        ms = max(1, int(ms))
        if ms == self._interval:
            return
        self._interval = ms
        if self._active:
            self._due = min(self._due, time.perf_counter() + ms / 1000.0)
            clock = frame_clock()
            clock._stagger(self)
            clock._retime()

    def interval(self) -> int:
        return self._interval

    def isActive(self) -> bool:
        return self._active

    def start(self, ms: Optional[int] = None):
        if ms is not None:
            self._interval = max(1, int(ms))
        # Como o QTimer: (re)começar conta um intervalo inteiro a partir de agora
        self._due = time.perf_counter() + self._interval / 1000.0
        self._active = True
        frame_clock()._attach(self)

    def stop(self):
        if not self._active:
            return
        self._active = False
        frame_clock()._detach(self)
