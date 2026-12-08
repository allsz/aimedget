"""
Rolagem suave no estilo do Lenis (https://lenis.darkroom.engineering) para as páginas do Hub.

O Qt rola a roda do mouse em saltos fixos por clique. Aqui a roda só move um ALVO; a cada quadro a posição
caminha até ele com amortecimento exponencial (`1 - exp(-LAMBDA * dt)`, o "damp" do Lenis): independe da taxa
do monitor (usa o tempo real entre quadros), freia sozinha ao chegar e acumula cliques seguidos num alvo só.

- Touchpad (`pixelDelta`) e Ctrl+roda passam direto: o touchpad já entrega movimento fino, e Ctrl não é rolagem.
- Arrastar a barra, PageUp/Down ou `setValue` de fora cancelam a animação e a posição segue de onde o usuário a pôs.
- Com `animations_enabled()` falso, tudo acontece na hora (comportamento padrão do Qt).
"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QScrollBar

from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.core.widget_animator import animations_enabled

WHEEL_STEP_PX = 100.0   # um clique de roda (120 unidades) = 100 px, como o Chrome/Lenis (wheelMultiplier 1)
LAMBDA = 9.0            # 1/s: ~0,35 s para cobrir 95% do caminho; mais alto = mais seco, mais baixo = mais deslizante
SNAP_PX = 0.4           # a menos disso do alvo, assenta e para o relógio
MAX_DT_S = 0.05         # um quadro travado não vira um salto gigante
# Nunca menos de 1 px por quadro (nem de MIN_SPEED_PX_S): a barra só tem posições inteiras, e o amortecimento puro
# passava os últimos ~400 ms de cada clique andando frações de pixel. Na tela isso era 1 px, parado, 1 px, parado,
# parado... (30, 20, 15 Hz) e a rolagem inteira parecia a 30 fps. Com o piso, a cauda anda 1 px a cada quadro e assenta.
MIN_STEP_PX = 1.0
MIN_SPEED_PX_S = 60.0


class SmoothScroller(QObject):
    """Dono da rolagem suave de uma barra vertical. A área de rolagem chama `handle_wheel` no `wheelEvent`."""

    scroll_started = Signal()
    scroll_finished = Signal()

    def __init__(self, bar: QScrollBar, parent: QObject | None = None):
        super().__init__(parent or bar)
        self._bar = bar
        self._pos = float(bar.value())
        self._target = self._pos
        self._last_set = bar.value()   # o último valor que NÓS escrevemos: diferente disso = mudança de fora
        self._last_t = 0.0
        self._timer = FrameTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._step)
        bar.valueChanged.connect(self._on_bar_changed)
        bar.rangeChanged.connect(self._on_range_changed)

    # --- Estado (testes/diagnóstico) ---

    def is_animating(self) -> bool:
        return self._timer.isActive()

    def target(self) -> float:
        return self._target

    # --- Roda ---

    def handle_wheel(self, event: QWheelEvent) -> bool:
        """True se a roda foi tratada aqui (o evento já foi aceito); False deixa o Qt rolar do jeito padrão."""
        if not animations_enabled() or not self._bar.isEnabled():
            return False
        if not event.pixelDelta().isNull():          # touchpad: já é fino
            return False
        if event.modifiers():                         # Ctrl+roda (zoom), Shift+roda (horizontal)...
            return False
        steps = event.angleDelta().y() / 120.0
        if steps == 0.0:
            return False
        if not self._timer.isActive():
            self._pos = self._target = float(self._bar.value())
        self._target = self._clamp(self._target - steps * WHEEL_STEP_PX)
        self._start()
        event.accept()
        return True

    # --- Animação ---

    def _start(self):
        if not self._timer.isActive():
            self._last_t = time.perf_counter()
            self._timer.start(refresh_interval_ms(self._bar))
            self.scroll_started.emit()

    def _step(self):
        now = time.perf_counter()
        dt = min(MAX_DT_S, max(0.0, now - self._last_t))
        self._last_t = now
        gap = self._target - self._pos
        step = max(abs(gap) * (1.0 - math.exp(-LAMBDA * dt)), MIN_STEP_PX, MIN_SPEED_PX_S * dt)
        if abs(gap) <= max(SNAP_PX, step):
            self._pos = self._target
        else:
            self._pos += math.copysign(step, gap)
        self._write(self._pos)
        if self._pos == self._target:
            self._timer.stop()
            self.scroll_finished.emit()

    def _write(self, pos: float):
        value = int(round(pos))
        self._last_set = value
        if self._bar.value() != value:
            self._bar.setValue(value)

    def _clamp(self, v: float) -> float:
        return max(float(self._bar.minimum()), min(float(self._bar.maximum()), v))

    # --- Mudanças vindas de fora (barra arrastada, teclado, setValue) ---

    def _on_bar_changed(self, value: int):
        if value == self._last_set:
            return
        was_active = self._timer.isActive()
        self._timer.stop()
        self._pos = self._target = float(value)
        self._last_set = value
        if was_active:
            self.scroll_finished.emit()

    def _on_range_changed(self, _lo: int, _hi: int):
        self._target = self._clamp(self._target)
        self._pos = self._clamp(self._pos)
