"""
Orbes do fundo ocioso puxados pelo mouse ("Spotlight", mockups/music-magnetic-orbs.html, estilo 09): com o mouse no
cartão, os dois vêm até ele, menores e mais brilhantes; ao sair, voltam à órbita. Nunca passa do ponto.

Duas coisas têm mola: o quanto puxa (`m`, 0 a 1) e o cursor suavizado. A órbita não entra na mola: com o mouse parado
tudo assenta, e o fundo volta aos 20 quadros por segundo da deriva em vez de seguir na taxa do monitor.
"""

REACH_MS = 600
RETURN_MS = 1200
PULL = 0.80        # 1 = em cima do cursor
SHRINK = 0.45      # quanto o orbe encolhe puxado por inteiro
SUBSTEPS = 4


def _omega(ms: float) -> float:
    """Frequência da mola crítica (amortecimento 1) que faz ~95% do caminho em `ms`."""
    return 4.74 / (ms / 1000.0)


class OrbMagnet:
    def __init__(self):
        self.reset()

    def reset(self):
        self.m = self._mv = 0.0
        self.x = self.y = self._vx = self._vy = 0.0

    def state(self) -> tuple[float, float, float] | None:
        """(x, y, m) para desenhar, em coordenadas do cartão; None = órbita livre."""
        return (self.x, self.y, self.m) if self.m > 0.0 else None

    def step(self, cursor: tuple[float, float] | None, dt: float) -> bool:
        """Avança `dt` segundos; True se algo mudou (pede um quadro)."""
        if cursor is None and self.m == 0.0:
            return False
        goal = 0.0 if cursor is None else 1.0
        if cursor is not None and self.m == 0.0:   # entrando: não há posição anterior para deslizar
            self.x, self.y = cursor
            self._vx = self._vy = 0.0
        cx, cy = cursor if cursor is not None else (self.x, self.y)
        if cursor is None:
            self._vx = self._vy = 0.0   # saindo: volta em linha reta de onde está
        before = (self.m, self.x, self.y)
        w = _omega(REACH_MS if cursor is not None else RETURN_MS)
        h = dt / SUBSTEPS
        for _ in range(SUBSTEPS):
            self._mv += (w * w * (goal - self.m) - 2.0 * w * self._mv) * h
            self._vx += (w * w * (cx - self.x) - 2.0 * w * self._vx) * h
            self._vy += (w * w * (cy - self.y) - 2.0 * w * self._vy) * h
            self.m += self._mv * h
            self.x += self._vx * h
            self.y += self._vy * h
        self.m = max(0.0, min(1.0, self.m))
        if abs(goal - self.m) < 0.002 and abs(self._mv) < 0.02:
            self.m, self._mv = goal, 0.0
        if abs(cx - self.x) + abs(cy - self.y) < 0.5 and abs(self._vx) + abs(self._vy) < 5.0:
            self.x, self.y, self._vx, self._vy = cx, cy, 0.0, 0.0
        return (self.m, self.x, self.y) != before
