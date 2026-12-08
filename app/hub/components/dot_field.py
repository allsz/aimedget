"""
Campo de losangos do tema Outono: o degradê com pontos atrás do Hub, que se abrem quando o mouse passa.

Protótipos: mockups/autumn-ridge-theme.html ("Parting grass", 420 ms, alcance 120 px) e
mockups/autumn-theme-options.html (as mesmas peças nas duas miniaturas do fundo).

- `DotGrid`: só desenho e física, sem widget. Guarda duas imagens prontas (só o degradê; degradê com os pontos
  parados). Em repouso custa um drawPixmap. Perto do mouse, só as células ativas são redesenhadas.
- `DotField`: o widget de fundo do Hub, atrás da barra lateral e das páginas. O relógio para sozinho quando os pontos
  assentam: mouse parado ou fora da janela = nenhum quadro.

Os cartões não são preenchidos pelo QSS nesse tema: o campo pinta o fundo de cada um (filtro de eventos) com o degradê
da altura onde ele está, sem os pontos, e por cima a película da rampa. O palco das miniaturas (StageCard) é uma
"janela" que mostra o campo com os pontos. Como tudo é lido na hora de pintar, rolar ou mover um cartão já basta.

Mola: a conta exata da mola amortecida por quadro (k e c de 420 ms), em vez de subpassos: mesmo movimento, uma só
multiplicação por eixo, o que importa porque são centenas de pontos por quadro em Python.
"""

import math
import time

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPixmap, QRegion, QTransform
from PySide6.QtWidgets import QFrame, QLabel, QWidget

from app.core import widget_animator
from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import refresh_interval_ms
from app.hub.backdrop import Ramp, ramp_for, rgb, sample_color, sample_size
from app.hub.components.tab_pill import ChipGroup
from app.hub.theme import HubTheme
from app.hub.ui_tokens import CARD_RADIUS

CELL = 13.0            # lado da célula (px)
REACH = 120.0          # alcance do mouse (px)
DURATION_S = 0.42
NAV_SAFE_PX = 430.0    # até aqui há texto da barra lateral direto no degradê...
NAV_SAFE_POS = 0.62    # ...então a rampa não passa desta posição antes disso (contraste)
DIM = 0.16             # força dos pontos atrás dos rótulos da barra lateral
STEPS = 64             # tons pré-calculados da rampa
HEAT_STEPS = 16
STILL_PX = 0.2          # deslocado menos que isto (e quase sem calor), o ponto fica na imagem pronta
STILL_HEAT = 0.03
OVERSCAN_PX = 192       # sobra da grade do Hub além da janela: arrastar a borda reaproveita a imagem pronta
SETTLE_MS = 150         # depois do arrasto, os tons são refeitos para a altura final
SCROLL_CACHE_TTL_MS = 1500   # libera o pixmap de rolagem após 1,5 s ocioso (0 MB em repouso)
MAX_SCROLL_CACHE_H = 3800    # limite de altura da página para o cache de rolagem (~12 MB máx.)

_OMEGA = 5.2 / DURATION_S
_ZETA = 0.55
_RISE_S = 0.14 * DURATION_S
_FALL_S = 0.32 * DURATION_S


def animations_enabled() -> bool:
    return widget_animator.animations_enabled()


def spring_step(dt: float) -> tuple[float, float, float, float]:
    """Matriz exata (xx, xv, vx, vv) da mola amortecida num passo `dt`: x' = xx*x + xv*v; v' = vx*x + vv*v."""
    wd = _OMEGA * math.sqrt(1.0 - _ZETA * _ZETA)
    e = math.exp(-_ZETA * _OMEGA * dt)
    c, s = math.cos(wd * dt), math.sin(wd * dt)
    z = _ZETA * _OMEGA / wd
    return e * (c + z * s), e * s / wd, -e * s * _OMEGA * _OMEGA / wd, e * (c - z * s)


def ridge(x: float) -> float:
    """Ondulação suave para o crescimento dos pontos não formar um horizonte reto."""
    return 0.035 * math.sin(x / 118.0 + 0.6) + 0.022 * math.sin(x / 47.0 + 2.0)


# Um losango é um quadrado girado 45°: com o pintor girado, cada cor sai num só drawRects (bem mais rápido que
# montar um polígono por ponto em Python, que passava de 10 ms por quadro)
_SQ = math.sqrt(0.5)


def _diamond(x: float, y: float, r: float) -> QRectF:
    """O losango de raio `r` como quadrado no sistema girado 45°."""
    side = r * 2.0 * _SQ
    return QRectF((x + y - r) * _SQ, (y - x - r) * _SQ, side, side)


class DotGrid:
    """Grade de losangos sobre o degradê. `y0` > 0 mostra só a parte de baixo da rampa (miniaturas)."""

    def __init__(self, cell: float = CELL, reach: float = REACH, y0: float = 0.0, nav_safe: bool = False,
                 overscan: float = 0.0):
        self.cell = cell
        self._overscan = int(math.ceil(overscan))
        self._grid_size = QSize(0, 0)   # área coberta pela grade e pelas imagens (o tamanho + a sobra)
        self._built_h = 0               # altura para a qual os tons foram calculados
        self._stale = False             # a altura mudou dentro da sobra: tons ainda da altura anterior
        self.reach = reach
        self._y0 = y0
        self._nav_safe = nav_safe
        self._ramp: Ramp | None = None
        self._size = QSize(0, 0)
        self._dim = QRectF()          # região onde os pontos ficam apagados (rótulos da barra lateral)
        self._cols = 0
        self._rows = 0
        self._bg: list[QColor] = []
        self._card_bg: list[QColor] = []
        self._bg_stops: list[tuple[float, QColor]] = []
        self._card_stops: list[tuple[float, QColor]] = []
        self._dots: list[tuple] = []
        self._radii: list[float] = []
        self._hot: tuple = (255, 255, 255)
        self._cells: list[tuple] = []     # por ponto: (x, y, tom, atrás dos rótulos?)
        self._brushes: dict[tuple, QColor] = {}
        self._plain: QPixmap | None = None
        self._full: QPixmap | None = None
        self._dpr = 1.0
        self.pointer: tuple[float, float] | None = None
        self.active: dict[int, list[float]] = {}   # índice -> [x, y, vx, vy, calor]

    # --- Configuração ---

    @property
    def ramp(self) -> Ramp | None:
        return self._ramp

    def set_ramp(self, ramp: Ramp | None):
        if ramp is self._ramp:
            return
        self._ramp = ramp
        self._plain = self._full = None
        self._bg_stops = []
        self._card_stops = []
        self._brushes.clear()
        if ramp is None:
            self.active.clear()
            return
        ks = [self._y0 + (1.0 - self._y0) * i / (STEPS - 1) for i in range(STEPS)]
        self._bg = [QColor(*(round(v) for v in sample_color(ramp.bg, k))) for k in ks]
        cr, cg, cb, ca = ramp.card
        self._card_bg = [
            QColor(
                round(c.red() + (cr - c.red()) * ca),
                round(c.green() + (cg - c.green()) * ca),
                round(c.blue() + (cb - c.blue()) * ca),
            )
            for c in self._bg
        ]
        self._dots = [sample_color(ramp.dots, k) for k in ks]
        self._radii = [sample_size(ramp.sizes, k) * self.cell for k in ks]
        self._hot = rgb(ramp.hot)

    def set_size(self, size: QSize):
        """Com sobra (`overscan`), um tamanho que cabe na grade já pronta não refaz nada: a largura não muda o tom de
        nenhum ponto, e a altura muda só um pouco (fica para `refresh`). Refazer tudo a cada passo do arrasto custava
        a maior parte de cada quadro do redimensionamento do Hub."""
        if size == self._size:
            return
        self._size = QSize(size)
        ov = self._overscan
        gw, gh = self._grid_size.width(), self._grid_size.height()
        if ov and size.width() <= gw <= size.width() + 3 * ov and size.height() <= gh <= size.height() + 3 * ov:
            if size.height() != self._built_h:
                self._stale = True
            return
        self._grid_size = QSize(size.width() + ov, size.height() + ov)
        self._cols = int(math.ceil(self._grid_size.width() / self.cell))
        self._rows = int(math.ceil(self._grid_size.height() / self.cell))
        self._built_h = size.height()
        self._stale = False
        self._plain = self._full = None
        self._bg_stops = []
        self._card_stops = []
        self._cells = []
        self.active.clear()   # o índice dos pontos muda com o número de colunas

    def is_stale(self) -> bool:
        return self._stale

    def refresh(self) -> bool:
        """Refaz os tons para a altura atual (depois do arrasto). True se algo mudou."""
        if not self._stale:
            return False
        self._stale = False
        self._built_h = self._size.height()
        self._plain = self._full = None
        self._bg_stops = []
        self._card_stops = []
        self._cells = []   # mesmas colunas: os pontos animados seguem válidos
        return True

    def set_dim(self, rect: QRectF):
        if rect != self._dim:
            self._dim = QRectF(rect)
            self._full = None
            self._cells = []

    # --- Geometria ---

    def position(self, y: float) -> float:
        """Posição na rampa (0..1) da altura `y`. Em janela baixa a parte de cima estica para o texto seguir legível."""
        h = max(1.0, float(self._size.height()))
        if self._nav_safe and NAV_SAFE_PX < h and NAV_SAFE_PX / h > NAV_SAFE_POS:
            if y <= NAV_SAFE_PX:
                return max(0.0, y / NAV_SAFE_PX * NAV_SAFE_POS)
            return min(1.0, NAV_SAFE_POS + (y - NAV_SAFE_PX) / (h - NAV_SAFE_PX) * (1.0 - NAV_SAFE_POS))
        return max(0.0, min(1.0, y / h))

    def center(self, idx: int) -> tuple[float, float]:
        return (idx % self._cols + 0.5) * self.cell, (idx // self._cols + 0.5) * self.cell

    def _tone(self, x: float, y: float) -> int:
        pos = self.position(y)
        pos += ridge(x) * min(1.0, pos * 1.6)
        return max(0, min(STEPS - 1, round(pos * (STEPS - 1))))

    def cells(self) -> list[tuple]:
        """Por ponto: (x, y, tom, atrás dos rótulos?). O tom é o de `_tone`, montado por linha e coluna: a altura só
        depende da linha e a ondulação só da coluna. Ponto a ponto (~4.400 chamadas) custava ~30 ms a cada mudança
        de tamanho, e arrastar a borda do Hub no Outono ia a ~18 quadros por segundo."""
        if not self._cells and self._rows and self._cols:
            c, top = self.cell, STEPS - 1
            xs = [(col + 0.5) * c for col in range(self._cols)]
            ridges = [ridge(x) for x in xs]
            dim = self._dim
            dim_x = [dim.left() <= x <= dim.right() for x in xs] if not dim.isEmpty() else None
            out = self._cells
            for row in range(self._rows):
                y = (row + 0.5) * c
                pos = self.position(y)
                lift = min(1.0, pos * 1.6)
                in_dim_row = dim_x is not None and dim.top() <= y <= dim.bottom()
                for col, x in enumerate(xs):
                    tone = round((pos + ridges[col] * lift) * top)
                    tone = 0 if tone < 0 else top if tone > top else tone
                    out.append((x, y, tone, in_dim_row and dim_x[col]))
        return self._cells

    def dirty_rect(self) -> QRect:
        """Retângulo de tudo o que está fora do repouso (com a folga do maior deslocamento)."""
        if not self.active:
            return QRect()
        cols = [i % self._cols for i in self.active]
        rows = [i // self._cols for i in self.active]
        c = self.cell
        pad = self.reach * 0.22 + c
        return QRectF(min(cols) * c - pad, min(rows) * c - pad, (max(cols) - min(cols) + 1) * c + 2 * pad,
                      (max(rows) - min(rows) + 1) * c + 2 * pad).toAlignedRect()

    # --- Física ---

    def _target(self, x: float, y: float, dim: bool) -> tuple[float, float, float]:
        if self.pointer is None:
            return 0.0, 0.0, 0.0
        dx, dy = x - self.pointer[0], y - self.pointer[1]
        d = math.hypot(dx, dy)
        if d >= self.reach:
            return 0.0, 0.0, 0.0
        q = 1.0 - d / self.reach
        u = q * q * (3.0 - 2.0 * q)
        m = DIM if dim else 1.0
        k = u * u * self.reach * 0.217 / (d + 1.0) * m
        return dx * k, dy * k, u * 0.45 * m

    def wake(self):
        """Ativa os pontos ao alcance do mouse."""
        if self.pointer is None or self._cols == 0:
            return
        px, py = self.pointer
        c, r = self.cell, self.reach
        for row in range(max(0, int((py - r) / c)), min(self._rows, int((py + r) / c) + 1)):
            for col in range(max(0, int((px - r) / c)), min(self._cols, int((px + r) / c) + 1)):
                idx = row * self._cols + col
                if idx not in self.active and math.hypot((col + 0.5) * c - px, (row + 0.5) * c - py) < r:
                    self.active[idx] = [0.0, 0.0, 0.0, 0.0, 0.0]

    def step(self, dt: float) -> bool:
        """Um quadro. Devolve True enquanto algo ainda se move."""
        self.wake()
        moving = False
        xx, xv, vx, vv = spring_step(dt)
        rise, fall = 1.0 - math.exp(-dt / _RISE_S), 1.0 - math.exp(-dt / _FALL_S)
        gone = []
        cells = self.cells()
        for idx, s in self.active.items():
            x, y, _tone, dim = cells[idx]
            tx, ty, th = self._target(x, y, dim)
            ox, oy, sx, sy, heat = s
            ex, ey = ox - tx, oy - ty
            s[0], s[2] = tx + xx * ex + xv * sx, vx * ex + vv * sx
            s[1], s[3] = ty + xx * ey + xv * sy, vx * ey + vv * sy
            s[4] = heat + (th - heat) * (rise if th > heat else fall)
            rest = (abs(s[0] - tx) < 0.05 and abs(s[1] - ty) < 0.05 and abs(s[2]) < 1.0 and abs(s[3]) < 1.0
                    and abs(s[4] - th) < 0.004)
            if not rest:
                moving = True
            else:
                s[0], s[1], s[2], s[3], s[4] = tx, ty, 0.0, 0.0, th
                if tx == 0.0 and ty == 0.0 and th == 0.0:
                    gone.append(idx)
        for idx in gone:
            del self.active[idx]
        return moving

    def snap(self):
        """Sem animações do Windows: os pontos só acendem, na hora e sem sair do lugar."""
        self.wake()
        for idx in list(self.active):
            x, y, _tone, dim = self.cells()[idx]
            _tx, _ty, th = self._target(x, y, dim)
            if th <= 0.0:
                del self.active[idx]
            else:
                self.active[idx][:] = [0.0, 0.0, 0.0, 0.0, th]

    # --- Desenho ---

    def _ensure(self, dpr: float):
        if self._ramp is None or self._size.isEmpty():
            return
        if dpr != self._dpr:
            self._dpr = dpr
            self._plain = self._full = None
        h = self._built_h   # tons e degradê da altura para a qual a grade foi feita
        w, gh = self._grid_size.width(), self._grid_size.height()
        px = QSize(max(1, round(w * dpr)), max(1, round(gh * dpr)))
        if self._plain is None:
            pm = QPixmap(px)
            pm.setDevicePixelRatio(dpr)
            p = QPainter(pm)
            grad = QLinearGradient(0, 0, 0, h)
            for i in range(33):
                y = i / 32.0
                grad.setColorAt(y, self._bg[round(self.position(y * h) * (STEPS - 1))])
            p.fillRect(QRectF(0, 0, w, gh), grad)   # abaixo da altura, a última cor (sobra)
            p.end()
            self._plain = pm
            self._full = None
        if self._full is None:
            pm = QPixmap(self._plain)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.rotate(45.0)
            bins: dict[tuple, list[QRectF]] = {}
            for x, y, tone, dim in self.cells():
                bins.setdefault((tone, dim), []).append(_diamond(x, y, self._radii[tone]))
            for (tone, dim), rects in bins.items():
                p.setBrush(self._color(tone, 0, dim))
                p.drawRects(rects)
            p.end()
            self._full = pm

    def _color(self, tone: int, heat: int, dim: bool) -> QColor:
        key = (tone, heat, dim)
        c = self._brushes.get(key)
        if c is None:
            f = heat / HEAT_STEPS
            c = QColor(*(round(a + (b - a) * f) for a, b in zip(self._dots[tone], self._hot)))
            c.setAlphaF(min(1.0, (0.22 + 0.3 * f) if dim else (0.82 + 0.18 * f)))
            self._brushes[key] = c
        return c

    def plain_pixmap(self, dpr: float) -> QPixmap | None:
        self._ensure(dpr)
        return self._plain

    def card_gradient(self, origin_y: float) -> QLinearGradient | None:
        """Degradê vertical opaco com fundo + película do cartão pré-misturados: 1 passada rápida em vez de
        QBrush(pixmap) + alpha-blending em CPU a cada quadro de rolagem."""
        if self._ramp is None or self._built_h <= 0 or not self._card_bg:
            return None
        if not self._card_stops:
            h = self._built_h
            self._card_stops = [
                (i / 32.0, self._card_bg[round(self.position(i / 32.0 * h) * (STEPS - 1))])
                for i in range(33)
            ]
        grad = QLinearGradient(0.0, -origin_y, 0.0, self._built_h - origin_y)
        grad.setStops(self._card_stops)
        return grad

    def plain_gradient(self, origin_y: float) -> QLinearGradient | None:
        """Degradê vertical opaco do fundo sem pontos (rótulos diretos sobre o campo)."""
        if self._ramp is None or self._built_h <= 0 or not self._bg:
            return None
        if not self._bg_stops:
            h = self._built_h
            self._bg_stops = [
                (i / 32.0, self._bg[round(self.position(i / 32.0 * h) * (STEPS - 1))])
                for i in range(33)
            ]
        grad = QLinearGradient(0.0, -origin_y, 0.0, self._built_h - origin_y)
        grad.setStops(self._bg_stops)
        return grad

    def paint(self, p: QPainter, clip: QRectF, dpr: float, holes: list[QRectF] | None = None):
        """Degradê + pontos da área `clip` (coordenadas da grade). `holes`: o que está coberto (não vale desenhar)."""
        self._ensure(dpr)
        if self._full is None:
            return
        p.save()
        p.setClipRect(clip, Qt.ClipOperation.IntersectClip)
        src = QRectF(clip.x() * dpr, clip.y() * dpr, clip.width() * dpr, clip.height() * dpr)
        p.drawPixmap(clip, self._full, src)
        if self.active:
            self._paint_active(p, clip, dpr, holes or [])
        p.restore()

    def _paint_active(self, p: QPainter, clip: QRectF, dpr: float, holes: list[QRectF]):
        c = self.cell
        cells = self.cells()
        x0, y0, x1, y1 = clip.left() - 40, clip.top() - 40, clip.right() + 40, clip.bottom() + 40
        covered = [(h.left() + 30, h.top() + 30, h.right() - 30, h.bottom() - 30) for h in holes]
        shown = []
        for i, st in self.active.items():
            if abs(st[0]) < STILL_PX and abs(st[1]) < STILL_PX and st[4] < STILL_HEAT:
                continue
            x, y, _tone, _dim = cells[i]
            if x0 < x < x1 and y0 < y < y1 and not any(a < x < d and b < y < e for a, b, d, e in covered):
                shown.append((i, st))
        if not shown:
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        # 1. Apaga os pontos parados dessas células (uma faixa por linha contínua de células)
        for x, y, n in _runs([i for i, _s in shown], self._cols):
            r = QRectF(x * c, y * c, n * c, c)
            p.drawPixmap(r, self._plain, QRectF(r.x() * dpr, r.y() * dpr, r.width() * dpr, r.height() * dpr))
        # 2. Desenha cada um onde está agora
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.rotate(45.0)
        bins: dict[tuple, list[QRectF]] = {}
        grow = 1.1 * c / CELL
        for idx, st in shown:
            x, y, tone, dim = cells[idx]
            heat = max(0.0, min(1.0, st[4]))
            rect = _diamond(x + st[0], y + st[1], min(self._radii[tone] + heat * grow, c * 0.62))
            bins.setdefault((tone, round(heat * HEAT_STEPS), dim), []).append(rect)
        for key, rects in bins.items():
            p.setBrush(self._color(*key))
            p.drawRects(rects)


def _runs(indices: list[int], cols: int):
    """Agrupa células vizinhas da mesma linha: (coluna, linha, quantas)."""
    start = prev = None
    for i in sorted(indices):
        if prev is not None and i == prev + 1 and i % cols != 0:
            prev = i
            continue
        if start is not None:
            yield start % cols, start // cols, prev - start + 1
        start = prev = i
    if start is not None:
        yield start % cols, start // cols, prev - start + 1


class _AutumnScrollLayer(QWidget):
    """
    Camada opaca temporária sobre `scroll.viewport()` apenas durante a rolagem suave no tema Outono.

    No tema Outono o QScrollArea é transparente sobre o DotField, impedindo o BitBlt nativo de scroll do Qt e
    forçando repintura de ~140 widgets a cada frame (~26 ms). Aqui pintamos:
      1) DotField vivo (losangos + degradê),
      2) placas de rótulos e gradientes dinâmicos `card_gradient(y)` de cada HubCard,
      3) janelas vivas de cada StageCard,
      4) 1 único blit do pixmap transparente com o miolo dos widgets (bordas, textos, switches, miniaturas).
    Resultado: 0% de diferença visual e ~4,3× menos tempo por frame (~6 ms).
    """

    def __init__(self, field: "DotField", viewport: QWidget):
        super().__init__(viewport)
        self._field = field
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._fg: QPixmap | None = None
        self._cards: list[QRectF] = []
        self._stages: list[QRectF] = []
        self._labels: list[QRectF] = []
        self._scroll_y: int = 0
        self.hide()

    def configure(self, fg: QPixmap, cards: list[QRectF], stages: list[QRectF], labels: list[QRectF], scroll_y: int):
        self._fg = fg
        self._cards = cards
        self._stages = stages
        self._labels = labels
        self._scroll_y = int(scroll_y)

    def set_scroll(self, y: int):
        y = int(y)
        if y != self._scroll_y:
            self._scroll_y = y
            if self.isVisible():
                self.update()

    def clear_cache(self):
        self._fg = None
        self._cards = []
        self._stages = []
        self._labels = []
        if self.isVisible():
            self.hide()

    def paintEvent(self, event):
        fg = self._fg
        grid = self._field._grid
        if fg is None or grid.ramp is None:
            return
        vp = self.parentWidget()
        shell = self._field.parentWidget()
        if vp is None or shell is None:
            return
        vp_in_shell = vp.mapTo(shell, QPoint(0, 0))
        dpr = self.devicePixelRatioF() or 1.0
        sy = float(self._scroll_y)
        vh = float(self.height())
        p = QPainter(self)
        p.setClipRegion(event.region())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 1. Fundo vivo do DotField (losangos + degradê), pulando pontos cobertos pelos cartões visíveis
        vis_cards_shell = [
            QRectF(cr.left() + vp_in_shell.x(), cr.top() - sy + vp_in_shell.y(), cr.width(), cr.height())
            for cr in self._cards if cr.bottom() - sy >= 0.0 and cr.top() - sy <= vh
        ]
        p.save()
        p.translate(-vp_in_shell)
        dirty_shell = QRectF(event.region().boundingRect().translated(vp_in_shell))
        grid.paint(p, dirty_shell, dpr, vis_cards_shell)
        p.restore()

        # 2. Placas limpas atrás de rótulos soltos no fundo
        c = grid.cell
        if self._labels:
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setPen(Qt.PenStyle.NoPen)
            for lr in self._labels:
                top_vp = lr.top() - sy
                bot_vp = lr.bottom() - sy
                if bot_vp < 0.0 or top_vp > vh:
                    continue
                origin_y = vp_in_shell.y() + top_vp
                grad = grid.plain_gradient(origin_y)
                if grad is None:
                    continue
                p.save()
                p.translate(lr.left(), top_vp)
                p.setBrush(grad)
                x_sh = vp_in_shell.x() + lr.left()
                y_sh = origin_y
                x0 = math.floor(x_sh / c) * c
                y0 = math.floor(y_sh / c) * c
                x1 = math.ceil((x_sh + lr.width()) / c) * c
                y1 = math.ceil((y_sh + lr.height()) / c) * c
                p.drawRect(QRectF(x0 - x_sh, y0 - y_sh, x1 - x0, y1 - y0))
                p.restore()
            p.restore()

        # 3. Gradiente dinâmico exato de cada HubCard na altura atual da rolagem
        p.setPen(Qt.PenStyle.NoPen)
        for cr in self._cards:
            top_vp = cr.top() - sy
            if cr.bottom() - sy < 0.0 or top_vp > vh:
                continue
            grad = grid.card_gradient(vp_in_shell.y() + top_vp)
            if grad is None:
                continue
            p.save()
            p.translate(cr.left(), top_vp)
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(0.0, 0.0, cr.width(), cr.height()).adjusted(0.5, 0.5, -0.5, -0.5),
                              CARD_RADIUS, CARD_RADIUS)
            p.restore()

        # 4. Janelas vivas de StageCard (losangos aparecendo por dentro do cartão)
        for sr in self._stages:
            top_vp = sr.top() - sy
            if sr.bottom() - sy < 0.0 or top_vp > vh:
                continue
            r_vp = QRectF(sr.left(), top_vp, sr.width(), sr.height())
            p.save()
            path = QPainterPath()
            path.addRoundedRect(r_vp.adjusted(0.5, 0.5, -0.5, -0.5), 8.0, 8.0)
            p.setClipPath(path, Qt.ClipOperation.IntersectClip)
            p.translate(-vp_in_shell)
            grid.paint(p, r_vp.translated(vp_in_shell), dpr)
            p.restore()

        # 5. Miolo transparente de todos os widgets em 1 único blit
        p.drawPixmap(QPointF(0.0, -sy), fg)
        p.end()


class DotField(QWidget):
    """Fundo do Hub no tema Outono. Nos outros temas fica oculto e não faz nada."""

    def __init__(self, shell: QWidget, sidebar: QWidget, stack: QWidget):
        super().__init__(shell)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._sidebar = sidebar
        self._stack = stack
        self._theme: HubTheme | None = None
        self._grid = DotGrid(nav_safe=True, overscan=OVERSCAN_PX)
        self._settle = QTimer(self)           # fim do arrasto da borda: tons da altura final
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(self._settle_size)
        self._watched: dict[int, QWidget] = {}   # cartões, palcos e rótulos que o campo pinta
        self._window_handle: QObject | None = None
        self._last = 0.0
        self._timer = FrameTimer(self)
        self._timer.timeout.connect(self._tick)
        self._suppress_targets = False
        self._scroll_hooked: set[int] = set()
        self._scroll_layer: _AutumnScrollLayer | None = None
        self._scroll_page_id: int | None = None
        self._scroll_fg: QPixmap | None = None
        self._scroll_fg_key: tuple | None = None
        self._scroll_geom: tuple = ([], [], [])
        self._scroll_ttl = QTimer(self)
        self._scroll_ttl.setSingleShot(True)
        self._scroll_ttl.setInterval(SCROLL_CACHE_TTL_MS)
        self._scroll_ttl.timeout.connect(self._drop_scroll_cache)
        shell.installEventFilter(self)
        self.hide()

    @property
    def grid(self) -> DotGrid:
        return self._grid

    def is_active(self) -> bool:
        return self._grid.ramp is not None

    def is_animating(self) -> bool:
        return self._timer.isActive()

    def set_theme(self, theme: HubTheme):
        self._drop_scroll_cache()
        self._theme = theme
        ramp = ramp_for(theme.mode, theme.backdrop)
        self._grid.set_ramp(ramp)
        if ramp is None:
            self._timer.stop()
            self._grid.pointer = None
            self._forget()
            self.hide()
            return
        self._fit()
        self.lower()
        self.show()
        self.rescan()
        self.update()

    def _fit(self):
        shell = self.parentWidget()
        self.setGeometry(shell.rect())
        self._grid.set_size(self.size())
        buttons = [b for b in self._sidebar.findChildren(QWidget) if b.property("class") == "NavButton"]
        rect = QRect()
        for b in buttons:
            rect = rect.united(QRect(b.mapTo(shell, QPoint(0, 0)), b.size()))
        self._grid.set_dim(QRectF(rect))

    def _settle_size(self):
        """Os tons mudam só um degrau em alguns pontos (a altura mudou pouco a cada passo): troca direta, sem foto."""
        if self._grid.refresh():
            self.update()
            for w in list(self._watched.values()):
                try:
                    w.update()
                except RuntimeError:   # já destruído (sai da lista no próximo rescan)
                    pass

    def card_color(self, w: QWidget) -> QColor:
        """Cor do cartão na altura do centro de `w`."""
        ramp = self._grid.ramp
        y = w.mapTo(self.parentWidget(), w.rect().center()).y()
        base = sample_color(ramp.bg, self._grid.position(y))
        r, g, b, a = ramp.card
        return QColor(*(round(u + (v - u) * a) for u, v in zip(base, (r, g, b))))

    # --- Cache de rolagem no Outono (Cached-Card Scroll) ---

    def _drop_scroll_cache(self):
        self._scroll_ttl.stop()
        self._scroll_fg = None
        self._scroll_fg_key = None
        self._scroll_geom = ([], [], [])
        if self._scroll_layer is not None:
            try:
                self._scroll_layer.clear_cache()
            except RuntimeError:
                self._scroll_layer = None

    def _hide_scroll_layer(self):
        if self._scroll_layer is not None:
            try:
                self._scroll_layer.hide()
            except RuntimeError:
                self._scroll_layer = None

    def _hook_page_scroll(self, page: QWidget):
        scroll = getattr(page, "scroll", None)
        smooth = getattr(scroll, "_smooth", None) if scroll is not None else None
        if smooth is None or id(page) in self._scroll_hooked:
            return
        self._scroll_hooked.add(id(page))
        smooth.scroll_started.connect(lambda p=page: self._on_scroll_started(p))
        smooth.scroll_finished.connect(lambda p=page: self._on_scroll_finished(p))
        scroll.verticalScrollBar().valueChanged.connect(lambda v, p=page: self._on_scroll_value(p, v))
        page.destroyed.connect(lambda _=None, k=id(page): self._scroll_hooked.discard(k))

    def _on_scroll_started(self, page: QWidget):
        if not self.is_active() or page is not self._stack.currentWidget() or not page.isVisible():
            return
        scroll = getattr(page, "scroll", None)
        content = getattr(page, "content_widget", None)
        if scroll is None or content is None:
            return
        vp = scroll.viewport()
        cw, ch = content.width(), content.height()
        if cw <= 0 or ch <= 0 or ch > MAX_SCROLL_CACHE_H or vp.width() <= 0 or vp.height() <= 0:
            return
        self._scroll_ttl.stop()
        dpr = self.devicePixelRatioF() or 1.0
        key = (id(page), cw, ch, dpr, self._theme)
        if self._scroll_fg is None or self._scroll_fg_key != key:
            cards, stages, labels = [], [], []
            for w in content.findChildren(QWidget):
                if not w.isVisible():
                    continue
                role = _role(w, content)
                if role is None:
                    continue
                tl = w.mapTo(content, QPoint(0, 0))
                if role == "card":
                    cards.append(QRectF(tl, w.size()))
                elif role == "stage":
                    stages.append(QRectF(tl, w.size()))
                else:
                    labels.append(QRectF(_text_rect(w).translated(tl)))
            pm = QPixmap(max(1, math.ceil(cw * dpr)), max(1, math.ceil(ch * dpr)))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            self._suppress_targets = True
            try:
                content.render(pm, QPoint(0, 0), QRegion(), QWidget.RenderFlag.DrawChildren)
            finally:
                self._suppress_targets = False
            self._scroll_fg = pm
            self._scroll_fg_key = key
            self._scroll_geom = (cards, stages, labels)

        if self._scroll_layer is None or self._scroll_layer.parentWidget() is not vp:
            if self._scroll_layer is not None:
                try:
                    self._scroll_layer.hide()
                    self._scroll_layer.deleteLater()
                except RuntimeError:
                    pass
            self._scroll_layer = _AutumnScrollLayer(self, vp)
            self._scroll_page_id = id(page)
        cards, stages, labels = self._scroll_geom
        self._scroll_layer.configure(self._scroll_fg, cards, stages, labels, scroll.verticalScrollBar().value())
        self._scroll_layer.setGeometry(vp.rect())
        self._scroll_layer.raise_()
        self._scroll_layer.show()

    def _on_scroll_value(self, page: QWidget, value: int):
        if self._scroll_layer is not None and self._scroll_page_id == id(page):
            try:
                if self._scroll_layer.isVisible():
                    self._scroll_layer.set_scroll(value)
            except RuntimeError:
                self._scroll_layer = None

    def _on_scroll_finished(self, page: QWidget):
        if self._scroll_page_id == id(page):
            self._hide_scroll_layer()
            if self._scroll_fg is not None:
                self._scroll_ttl.start()

    # --- Quem o campo pinta ---

    def rescan(self):
        """Passa a pintar os cartões da página atual (chamar ao trocar de página ou quando a página muda)."""
        page = self._stack.currentWidget()
        if self._scroll_page_id is not None and (page is None or id(page) != self._scroll_page_id):
            self._drop_scroll_cache()
        if not self.is_active() or page is None:
            return
        self._hook_page_scroll(page)
        content = getattr(page, "content_widget", page)
        targets: list[QWidget] = [content]
        for w in content.findChildren(QWidget):
            if _role(w, content) is not None:
                targets.append(w)
        for w in targets:
            if id(w) not in self._watched:
                self._watched[id(w)] = w
                w.installEventFilter(self)
                w.destroyed.connect(lambda _=None, k=id(w): self._watched.pop(k, None))

    def _forget(self):
        for w in list(self._watched.values()):
            try:
                w.removeEventFilter(self)
            except RuntimeError:
                pass
        self._watched.clear()

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self._window_handle:
            if kind == QEvent.Type.MouseMove:
                self._point(event.position())
            elif kind in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress):
                self._drop_scroll_cache()
            elif kind in (QEvent.Type.Leave, QEvent.Type.Hide):
                self._point(None)
                self._drop_scroll_cache()
            return False
        if not self.is_active():
            return False
        if obj is self.parentWidget():
            if kind == QEvent.Type.Resize:
                self._drop_scroll_cache()
                self._fit()
                if self._grid.is_stale():
                    self._settle.start()
            return False
        if id(obj) in self._watched:
            if kind == QEvent.Type.Paint:
                if not self._suppress_targets:
                    self._paint_target(obj, event.region())
            elif kind == QEvent.Type.LayoutRequest:   # só o conteúdo da página avisa: cartões novos
                if not self._suppress_targets:
                    self._drop_scroll_cache()
                    self.rescan()
        return False

    def _paint_target(self, w: QWidget, region: QRegion):
        page = self._stack.currentWidget()
        content = getattr(page, "content_widget", page)
        role = _role(w, content) if w is not content else None
        ramp = self._grid.ramp
        if role is None or ramp is None:
            return
        origin = w.mapTo(self.parentWidget(), QPoint(0, 0))
        dpr = self.devicePixelRatioF()
        p = QPainter(w)
        p.setClipRegion(region)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if role == "stage":
            path = QPainterPath()
            path.addRoundedRect(QRectF(w.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
            p.setClipPath(path, Qt.ClipOperation.IntersectClip)
            p.translate(-origin)
            self._grid.paint(p, QRectF(region.boundingRect().translated(origin)), dpr)
        elif role == "card":
            grad = self._grid.card_gradient(float(origin.y()))
            if grad is None:
                return
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            rect = QRectF(w.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            p.drawRoundedRect(rect, CARD_RADIUS, CARD_RADIUS)
        else:   # rótulo direto no fundo: o degradê sem pontos, em células inteiras para não cortar losangos
            grad = self._grid.plain_gradient(float(origin.y()))
            if grad is None:
                return
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            c = self._grid.cell
            text = _text_rect(w).translated(origin)
            x0, y0 = math.floor(text.left() / c) * c, math.floor(text.top() / c) * c
            x1, y1 = math.ceil((text.right() + 1) / c) * c, math.ceil((text.bottom() + 1) / c) * c
            p.drawRect(QRectF(x0 - origin.x(), y0 - origin.y(), x1 - x0, y1 - y0))
        p.end()

    # --- Mouse ---

    def showEvent(self, event):
        super().showEvent(event)
        self.watch_window()

    def watch_window(self):
        """Ouve o mouse na janela nativa: vale em qualquer ponto dela, sem ligar rastreio em cada widget."""
        handle = self.window().windowHandle()
        if handle is not None and handle is not self._window_handle:
            self._window_handle = handle
            handle.installEventFilter(self)

    def _point(self, pos: QPointF | None):
        if not self.is_active() or not self.isVisible():
            return
        if pos is not None:
            local = self.mapFrom(self.window(), pos.toPoint())
            self._grid.pointer = (float(local.x()), float(local.y()))
        elif self._grid.pointer is None:
            return
        else:
            self._grid.pointer = None
        if not animations_enabled():
            before = self._grid.dirty_rect()
            self._grid.snap()
            self.update(before.united(self._grid.dirty_rect()))
            return
        if not self._timer.isActive():
            self._last = time.perf_counter()
            self._timer.start(refresh_interval_ms(self))

    def _tick(self):
        now = time.perf_counter()
        dt = max(0.0, min(0.034, now - self._last))
        self._last = now
        before = self._grid.dirty_rect()
        moving = self._grid.step(dt)
        self._invalidate(before.united(self._grid.dirty_rect()))
        if not moving or not self.isVisible():
            self._timer.stop()

    def _cards(self, css: str = "HubCard") -> list[QWidget]:
        return [w for w in self._watched.values() if w.property("class") == css]

    def _invalidate(self, rect: QRect):
        """Repinta só onde os pontos aparecem: fora dos cartões, mais os palcos."""
        if rect.isEmpty():
            return
        shell = self.parentWidget()

        def area(w: QWidget, inset: int = 0) -> QRegion:
            return QRegion(QRect(w.mapTo(shell, QPoint(0, 0)), w.size()).adjusted(inset, inset, -inset, -inset))

        region, stages = QRegion(rect), QRegion()
        for w in self._cards():
            if w.isVisible():
                region = region.subtracted(area(w, 1))
        for w in self._cards("StageCard"):
            if w.isVisible():
                stages = stages.united(area(w))
        self.update(region.united(stages.intersected(rect)))
        if self._scroll_layer is not None:
            try:
                if self._scroll_layer.isVisible():
                    vp = self._scroll_layer.parentWidget()
                    vp_in_shell = vp.mapTo(shell, QPoint(0, 0))
                    r_vp = rect.translated(-vp_in_shell).intersected(vp.rect())
                    if not r_vp.isEmpty():
                        self._scroll_layer.update(r_vp)
            except RuntimeError:
                self._scroll_layer = None

    def paintEvent(self, event):
        shell = self.parentWidget()
        p = QPainter(self)
        p.setClipRegion(event.region())
        cards = [QRectF(QRect(w.mapTo(shell, QPoint(0, 0)), w.size())) for w in self._cards() if w.isVisible()]
        self._grid.paint(p, QRectF(event.region().boundingRect()), self.devicePixelRatioF(), cards)
        p.end()


def surface_color(w: QWidget, theme: HubTheme) -> QColor:
    """Cor do cartão atrás do widget: com o fundo vivo, a película do cartão sobre o degradê daquela altura."""
    field = getattr(w.window(), "dot_field", None)
    if not theme.backdrop or field is None or not field.is_active():
        return QColor(theme.panel)
    return field.card_color(w)


def _role(w: QWidget, content: QWidget) -> str | None:
    """O que o campo pinta no widget: 'card', 'stage', 'label' (texto direto no fundo) ou nada."""
    css = w.property("class")
    if css == "HubCard":
        return "card"
    if css == "StageCard":
        return "stage"
    if isinstance(w, (QLabel, ChipGroup)) and not _inside_frame(w, content):
        return "label"
    return None


def _inside_frame(w: QWidget, content: QWidget) -> bool:
    """Está dentro de um cartão (ou de outra moldura com fundo próprio)?"""
    p = w.parentWidget()
    while p is not None and p is not content:
        if isinstance(p, QFrame) and not isinstance(p, QLabel):
            return True
        p = p.parentWidget()
    return False


def _text_rect(w: QWidget) -> QRect:
    if isinstance(w, QLabel):
        fm = w.fontMetrics()
        flags = int(w.alignment()) | (int(Qt.TextFlag.TextWordWrap) if w.wordWrap() else 0)
        return fm.boundingRect(w.contentsRect(), flags, w.text()).adjusted(-4, 0, 6, 0)
    return w.rect()
