"""
Entrada dos widgets ao abrir o app ("Sweep da bandeja", estilo 01 de `mockups/app-start-quit-motion.html`).

Os widgets abrem no `start_all`, antes do `app.exec()`. A entrada de antes começava ali e o relógio dela corria
enquanto o app ainda montava os outros widgets, a bandeja e o Hub: quando saía o primeiro quadro ela já tinha
acabado, e o widget "pulava" no lugar (no build de desenvolvimento e no instalado). Agora, entre `begin()` e a
liberação, quem abre aparece invisível, SWEEP_PX para o lado da barra de tarefas (`SlideFadeAnimator.enter_held`), e
espera. Com o laço de eventos rodando e o app desenhando liso (SMOOTH_FRAMES batidas seguidas do relógio de quadros
no ritmo do monitor; no máximo RELEASE_TIMEOUT_MS), todos entram juntos com a mola SLIDE e o fade da troca de área.
"""

from __future__ import annotations

import time

import shiboken6
from PySide6.QtCore import QObject, QTimer

from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import refresh_interval_ms

SMOOTH_FRAMES = 2          # batidas seguidas no ritmo do monitor: o laço já não trava (primeiras pinturas feitas)
SMOOTH_SLACK = 1.5         # uma batida até 1,5 período depois da anterior ainda conta como lisa
RELEASE_TIMEOUT_MS = 1500  # nunca espera mais que isso (PC ocupado no logon): entra mesmo assim


class StartupReveal(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending = False
        self._held = []
        self._clock: FrameTimer | None = None
        self._last = 0.0
        self._smooth = 0
        self._deadline = 0.0

    def begin(self):
        """Antes de abrir os widgets: daqui até a liberação, quem abre espera para entrar junto."""
        self._pending = True

    def is_pending(self) -> bool:
        return self._pending

    def hold(self, animator):
        self._held.append(animator)

    def release_when_settled(self):
        """Logo antes do `app.exec()`: a espera só começa com o laço de eventos rodando."""
        if self._pending:
            QTimer.singleShot(0, self, self._watch)

    def _watch(self):
        if not self._pending:
            return
        self._deadline = time.perf_counter() + RELEASE_TIMEOUT_MS / 1000.0
        self._last = 0.0
        self._smooth = 0
        self._clock = FrameTimer(self)
        self._clock.timeout.connect(self._on_frame)
        self._clock.start(refresh_interval_ms())

    def _on_frame(self):
        now = time.perf_counter()
        period = refresh_interval_ms() / 1000.0
        if self._last and now - self._last <= period * SMOOTH_SLACK:
            self._smooth += 1
        else:
            self._smooth = 0
        self._last = now
        if self._smooth >= SMOOTH_FRAMES or now >= self._deadline:
            self.release()

    def release(self):
        """Todos os que esperam entram agora, juntos."""
        if self._clock is not None:
            self._clock.stop()
            self._clock.deleteLater()
            self._clock = None
        self._pending = False
        held, self._held = self._held, []
        for animator in held:
            if shiboken6.isValid(animator):
                animator.release_hold()


_reveal: StartupReveal | None = None


def startup_reveal() -> StartupReveal:
    global _reveal
    if _reveal is None or not shiboken6.isValid(_reveal):
        _reveal = StartupReveal()
    return _reveal
