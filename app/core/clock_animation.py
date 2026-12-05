"""
`ClockAnimation`: o pedaço do QVariantAnimation que o app usa, movido pelo relógio de quadros compartilhado.

O QVariantAnimation anda num timer próprio do Qt (16 ms) que não segue o vblank do monitor: no Hub, a saída do
"Parear" e as dobras tropeçavam como qualquer animação de timer (ver `app/core/vblank.py`). O PySide6 não expõe o
QAnimationDriver para trocar esse timer, então as animações do app usam esta classe, que bate no `FrameTimer`.

Substituto direto: `setStartValue`/`setEndValue`/`setDuration`/`setEasingCurve`, `start`/`stop`/`pause`/`resume`,
`setCurrentTime`, `state()` (com `State.Running` etc.), `currentValue`/`currentTime`, sinais `valueChanged(valor)` e
`finished()`. Valores: números (int volta int) e QColor. Como no Qt: `start()` emite o valor inicial, `stop()` não
emite `finished`, e `setCurrentTime(duração)` numa animação rodando a termina (emite o valor final e `finished`).
"""

from __future__ import annotations

import time
from typing import Any, Optional

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QObject, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget

from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms


def _lerp(a: Any, b: Any, f: float) -> Any:
    if isinstance(a, QColor) or isinstance(b, QColor):
        a, b = QColor(a), QColor(b)
        return QColor.fromRgbF(a.redF() + (b.redF() - a.redF()) * f, a.greenF() + (b.greenF() - a.greenF()) * f,
                               a.blueF() + (b.blueF() - a.blueF()) * f, a.alphaF() + (b.alphaF() - a.alphaF()) * f)
    value = a + (b - a) * f
    if isinstance(a, int) and isinstance(b, int) and not isinstance(a, bool):
        return int(round(value))
    return value


class ClockAnimation(QObject):
    """Animação de um valor no relógio de quadros (no vblank do monitor). Veja o topo do módulo."""

    State = QAbstractAnimation.State
    valueChanged = Signal(object)
    finished = Signal()

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._start: Any = 0.0
        self._end: Any = 1.0
        self._duration = 250
        self._curve = QEasingCurve(QEasingCurve.Type.Linear)
        self._state = QAbstractAnimation.State.Stopped
        self._time_ms = 0.0
        self._t0 = 0.0
        self._value: Any = None
        self._timer = FrameTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)

    # --- Configuração ---

    def setStartValue(self, value):
        self._start = value

    def startValue(self):
        return self._start

    def setEndValue(self, value):
        self._end = value

    def endValue(self):
        return self._end

    def setDuration(self, ms: int):
        self._duration = max(0, int(ms))

    def duration(self) -> int:
        return self._duration

    def setEasingCurve(self, curve):
        self._curve = QEasingCurve(curve)

    def easingCurve(self) -> QEasingCurve:
        return QEasingCurve(self._curve)

    # --- Estado ---

    def state(self) -> QAbstractAnimation.State:
        return self._state

    def currentTime(self) -> int:
        return int(self._time_ms)

    def currentValue(self):
        return self._value

    # --- Controle ---

    def start(self):
        self._timer.stop()
        self._state = QAbstractAnimation.State.Running
        self._time_ms = 0.0
        self._t0 = time.perf_counter()
        self._emit_at(0.0)
        if self._duration <= 0:
            self._finish()
            return
        if self._state == QAbstractAnimation.State.Running:   # o valor inicial pode ter parado/reiniciado a animação
            self._run_timer()

    def stop(self):
        self._timer.stop()
        self._state = QAbstractAnimation.State.Stopped

    def pause(self):
        if self._state != QAbstractAnimation.State.Running:
            return
        self._time_ms = self._elapsed_ms()
        self._timer.stop()
        self._state = QAbstractAnimation.State.Paused

    def resume(self):
        if self._state != QAbstractAnimation.State.Paused:
            return
        self._state = QAbstractAnimation.State.Running
        self._t0 = time.perf_counter() - self._time_ms / 1000.0
        self._run_timer()

    def setCurrentTime(self, ms: int):
        ms = max(0.0, min(float(ms), float(self._duration)))
        self._time_ms = ms
        if self._state == QAbstractAnimation.State.Running:
            self._t0 = time.perf_counter() - ms / 1000.0
        self._emit_at(ms)
        if ms >= self._duration and self._state != QAbstractAnimation.State.Stopped:
            self._finish()

    # --- Quadros ---

    def _run_timer(self):
        owner = self.parent()
        while owner is not None and not isinstance(owner, QWidget):
            owner = owner.parent()
        self._timer.start(refresh_interval_ms(owner) or FRAME_MS)   # na taxa do monitor de quem anima

    def _elapsed_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000.0

    def _tick(self):
        if self._state != QAbstractAnimation.State.Running:
            self._timer.stop()
            return
        ms = min(self._elapsed_ms(), float(self._duration))
        self._time_ms = ms
        self._emit_at(ms)
        if ms >= self._duration and self._state == QAbstractAnimation.State.Running:
            self._finish()

    def _emit_at(self, ms: float):
        progress = 1.0 if self._duration <= 0 else max(0.0, min(1.0, ms / self._duration))
        if progress >= 1.0:
            self._value = self._end   # exato (0.1 + (0.3 - 0.1) não dá 0.3)
        else:
            self._value = _lerp(self._start, self._end, self._curve.valueForProgress(progress))
        self.valueChanged.emit(self._value)

    def _finish(self):
        self._timer.stop()
        self._time_ms = float(self._duration)
        if self._value != self._end:
            self._value = self._end
            self.valueChanged.emit(self._value)
        self._state = QAbstractAnimation.State.Stopped
        self.finished.emit()
