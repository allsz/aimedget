"""
Peças de movimento das skins mínimas (Clima e Desempenho), puras (sem Qt), no modelo das molas do app:
massa 1, Euler semi-implícito, 4 subpassos (ver `Spring` em `app/hub/components/city_list.py`).

- `Spring`: mola com alvo que pode mudar no meio do caminho (células, divisores, fileira do FPS).
- `SpringCurve`: a mola de 0 a 1 tabelada no tempo (subida a 50%, inclinação, troca de métrica "Rolo").
- `Tween`: transição no jeito do CSS (`transition`), reversível no meio: volta do ponto em que está, na fração da
  duração que falta (hover do Clima).
- `approach`: aproximação exponencial (opacidades com constante de tempo).

Tudo recebe o tempo em segundos; sem animações do Windows, quem usa pula direto para o fim.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Callable

SUBSTEPS = 4

MORPH = (320.0, 20.0)
SLIDE = (420.0, 34.0)
SETTLE = (380.0, 30.0)


class Spring:
    """Mola amortecida (massa 1) com alvo `t`; `step(dt)` avança `dt` segundos em 4 subpassos."""

    __slots__ = ("x", "t", "v", "k", "c")

    def __init__(self, x: float, kc: tuple[float, float]):
        self.x = self.t = float(x)
        self.v = 0.0
        self.k, self.c = kc

    def step(self, dt: float):
        if dt <= 0.0 or self.settled():
            if self.settled():
                self.x, self.v = self.t, 0.0
            return
        h = dt / SUBSTEPS
        for _ in range(SUBSTEPS):
            a = self.k * (self.t - self.x) - self.c * self.v
            self.v += a * h
            self.x += self.v * h
        if self.settled():
            self.x, self.v = self.t, 0.0

    def settled(self) -> bool:
        return abs(self.t - self.x) < 1e-4 and abs(self.v) < 1e-3

    def snap(self, x: float | None = None):
        self.x = self.t = float(self.t if x is None else x)
        self.v = 0.0


@lru_cache(maxsize=8)
def _table(k: float, c: float) -> tuple[tuple[float, ...], float]:
    """A mola de 0 a 1 amostrada a 240 Hz até assentar: (amostras, duração em s)."""
    dt = 1.0 / 240.0
    x = v = t = 0.0
    xs = [0.0]
    for _ in range(2400):
        for _ in range(SUBSTEPS):
            a = k * (1.0 - x) - c * v
            v += a * dt / SUBSTEPS
            x += v * dt / SUBSTEPS
        t += dt
        xs.append(x)
        if t > 0.12 and abs(1.0 - x) < 0.0015 and abs(v) < 0.02:
            break
    xs[-1] = 1.0
    return tuple(xs), t


class SpringCurve:
    """Progresso 0..1 (pode passar de 1 no caminho) de uma mola que parte do repouso, pelo tempo decorrido."""

    def __init__(self, kc: tuple[float, float]):
        self.samples, self.duration = _table(*kc)

    def at(self, elapsed: float) -> float:
        if elapsed <= 0.0:
            return 0.0
        i = elapsed * 240.0
        if i >= len(self.samples) - 1:
            return 1.0
        i0 = int(i)
        a, b = self.samples[i0], self.samples[i0 + 1]
        return a + (b - a) * (i - i0)


MORPH_CURVE = SpringCurve(MORPH)
SLIDE_CURVE = SpringCurve(SLIDE)
SETTLE_CURVE = SpringCurve(SETTLE)


class Tween:
    """
    Valor que vai até o alvo em `duration` segundos pela curva `ease`. Mudar o alvo no meio recomeça do valor atual,
    com a duração encurtada pela distância (como o CSS faz ao inverter uma transição).
    """

    __slots__ = ("start", "target", "t0", "dur", "duration", "ease")

    def __init__(self, value: float, duration: float, ease: Callable[[float], float]):
        self.start = self.target = float(value)
        self.t0 = -1e9
        self.dur = self.duration = float(duration)
        self.ease = ease

    def set(self, target: float, now: float, animate: bool = True):
        target = float(target)
        if target == self.target:
            return
        cur = self.value(now)
        if not animate:
            self.start = self.target = target
            self.t0 = -1e9
            return
        self.start, self.target, self.t0 = cur, target, now
        self.dur = max(0.02, self.duration * min(1.0, abs(target - cur)))   # valores de 0 a 1

    def value(self, now: float) -> float:
        if now >= self.t0 + self.dur:
            return self.target
        p = max(0.0, (now - self.t0) / self.dur)
        return self.start + (self.target - self.start) * self.ease(p)

    def busy(self, now: float) -> bool:
        return now < self.t0 + self.dur


def approach(cur: float, want: float, dt: float, tau: float, animated: bool = True) -> float:
    """Aproxima `cur` de `want` com constante de tempo `tau` (s); a menos de 0,002, chega."""
    if not animated or tau <= 0.0:
        return want
    nxt = cur + (want - cur) * (1.0 - math.exp(-max(0.0, dt) / tau))
    return want if abs(nxt - want) < 0.002 else nxt


def smoothstep(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def clamp(v: float, a: float, b: float) -> float:
    return a if v < a else b if v > b else v


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t
