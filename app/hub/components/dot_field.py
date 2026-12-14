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
import os
import threading
import time

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRegion, QTransform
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
SETTLE_MS = 120         # depois do arrasto, os tons são refeitos em background para a altura final
TILE_COLS = 56          # múltiplo de 4: TILE_W * dpr é inteiro exato em 1.0/1.25/1.5/1.75/2.0
TILE_W = TILE_COLS * CELL   # 728 px — período exato da ondulação `ridge(x)`

_W1 = 2.0 * math.pi / TILE_W
_W2 = 6.0 * math.pi / TILE_W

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
    """Ondulação suave periódica em `TILE_W` (728 px): permite ladrilhar horizontalmente sem emenda até 4K+."""
    return 0.035 * math.sin(x * _W1 + 0.6) + 0.022 * math.sin(x * _W2 + 2.0)


# Um losango é um quadrado girado 45°: com o pintor girado, cada cor sai num só drawRects (bem mais rápido que
# montar um polígono por ponto em Python, que passava de 10 ms por quadro)
_SQ = math.sqrt(0.5)


def _diamond(x: float, y: float, r: float) -> QRectF:
    """O losango de raio `r` como quadrado no sistema girado 45°."""
    side = r * 2.0 * _SQ
    return QRectF((x + y - r) * _SQ, (y - x - r) * _SQ, side, side)


def _pos_for_height(y: float, h: float, nav_safe: bool) -> float:
    h = max(1.0, float(h))
    if nav_safe and NAV_SAFE_PX < h and NAV_SAFE_PX / h > NAV_SAFE_POS:
        if y <= NAV_SAFE_PX:
            return max(0.0, y / NAV_SAFE_PX * NAV_SAFE_POS)
        return min(1.0, NAV_SAFE_POS + (y - NAV_SAFE_PX) / (h - NAV_SAFE_PX) * (1.0 - NAV_SAFE_POS))
    return max(0.0, min(1.0, y / h))


def _render_grid_images(
    built_h: int,
    tile_w: int,
    grid_h: int,
    dpr: float,
    cell: float,
    nav_safe: bool,
    bg_rgbs: tuple[tuple[int, int, int], ...],
    dot_rgbs: tuple[tuple[int, int, int], ...],
    radii: tuple[float, ...],
    dim_rect: tuple[float, float, float, float] | None,
) -> tuple[QImage, QImage, QImage | None, QRectF]:
    """Rasteriza em `QImage` (100% thread-safe fora da GUI thread):
    - `plain_img`: faixa vertical 1×H do degradê (5 KB em vez de 10 MB!)
    - `tile_img`: ladrilho horizontal `tile_w × grid_h` (728 px no Hub: 3,4x menos losangos em 1080p!)
    - `dim_img`: recorte pequeno atrás dos rótulos da barra lateral (quando `dim_rect` não é vazio).
    """
    h = max(1, int(built_h))
    gh = max(1, int(grid_h))
    tw = max(1, int(tile_w))
    top = STEPS - 1

    grad = QLinearGradient(0.0, 0.0, 0.0, float(h))
    for i in range(33):
        frac = i / 32.0
        r, g, b = bg_rgbs[round(_pos_for_height(frac * h, h, nav_safe) * top)]
        grad.setColorAt(frac, QColor(r, g, b))

    # 1. Faixa vertical 1D do degradê (usada ao apagar células ativas em _paint_active)
    plain_img = QImage(max(1, round(dpr)), max(1, round(gh * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    plain_img.setDevicePixelRatio(dpr)
    p = QPainter(plain_img)
    p.fillRect(QRectF(0.0, 0.0, 1.0, float(gh)), grad)
    p.end()

    # 2. Ladrilho principal sem dim (ladrilhado horizontalmente em qualquer largura)
    tile_cols = max(1, int(math.ceil(tw / cell)))
    tile_rows = max(1, int(math.ceil(gh / cell)))
    tile_img = QImage(max(1, round(tw * dpr)), max(1, round(gh * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    tile_img.setDevicePixelRatio(dpr)
    p = QPainter(tile_img)
    p.fillRect(QRectF(0.0, 0.0, float(tw), float(gh)), grad)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.rotate(45.0)

    xs = [(col + 0.5) * cell for col in range(tile_cols)]
    ridges = [ridge(x) for x in xs]
    bins: dict[int, list[QRectF]] = {}
    for row in range(tile_rows):
        y = (row + 0.5) * cell
        pos = _pos_for_height(y, h, nav_safe)
        lift = min(1.0, pos * 1.6)
        for col, x in enumerate(xs):
            tone = round((pos + ridges[col] * lift) * top)
            tone = 0 if tone < 0 else top if tone > top else tone
            bins.setdefault(tone, []).append(_diamond(x, y, radii[tone]))
    for tone, rects in bins.items():
        dr, dg, db = dot_rgbs[tone]
        col_c = QColor(dr, dg, db)
        col_c.setAlphaF(0.82)
        p.setBrush(col_c)
        p.drawRects(rects)
    p.end()

    # 3. Recorte atenuado atrás dos rótulos da barra lateral (tipicamente ~200x400 px)
    dim_img: QImage | None = None
    dim_clip = QRectF()
    if dim_rect is not None:
        dx0, dy0, dw, dh = dim_rect
        if dw > 0.0 and dh > 0.0:
            c0 = max(0, int(math.floor(dx0 / cell)) - 1)
            r0 = max(0, int(math.floor(dy0 / cell)) - 1)
            c1 = int(math.ceil((dx0 + dw) / cell)) + 1
            r1 = min(tile_rows, int(math.ceil((dy0 + dh) / cell)) + 1)
            cx0, cy0 = c0 * cell, r0 * cell
            cw, ch = max(cell, (c1 - c0) * cell), max(cell, (r1 - r0) * cell)
            dim_clip = QRectF(cx0, cy0, cw, ch)
            dim_img = QImage(max(1, round(cw * dpr)), max(1, round(ch * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
            dim_img.setDevicePixelRatio(dpr)
            p = QPainter(dim_img)
            p.translate(-cx0, -cy0)
            p.fillRect(dim_clip, grad)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.rotate(45.0)
            dx1, dy1 = dx0 + dw, dy0 + dh
            dbins: dict[tuple[int, bool], list[QRectF]] = {}
            for row in range(r0, r1):
                y = (row + 0.5) * cell
                pos = _pos_for_height(y, h, nav_safe)
                lift = min(1.0, pos * 1.6)
                in_y = dy0 <= y <= dy1
                for col in range(c0, c1):
                    x = (col + 0.5) * cell
                    tone = round((pos + ridge(x) * lift) * top)
                    tone = 0 if tone < 0 else top if tone > top else tone
                    is_dim = in_y and (dx0 <= x <= dx1)
                    dbins.setdefault((tone, is_dim), []).append(_diamond(x, y, radii[tone]))
            for (tone, is_dim), rects in dbins.items():
                dr, dg, db = dot_rgbs[tone]
                col_c = QColor(dr, dg, db)
                col_c.setAlphaF(0.22 if is_dim else 0.82)
                p.setBrush(col_c)
                p.drawRects(rects)
            p.end()

    return plain_img, tile_img, dim_img, dim_clip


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
        self._bg_grad: QLinearGradient | None = None
        self._card_grad: QLinearGradient | None = None
        self._full_brush: QBrush | None = None
        self._dots: list[tuple] = []
        self._radii: list[float] = []
        self._hot: tuple = (255, 255, 255)
        self._cells: list[tuple] = []     # por ponto: (x, y, tom, atrás dos rótulos?)
        self._brushes: dict[tuple, QColor] = {}
        self._plain: QPixmap | None = None
        self._full: QPixmap | None = None
        self._dim_strip: QPixmap | None = None
        self._dim_clip: QRectF = QRectF()
        self._dim_built = False
        self._tile_w: int = 0
        self._full_h: int = 0
        self._dpr = 1.0
        self.pointer: tuple[float, float] | None = None
        self.active: dict[int, list[float]] = {}   # índice -> [x, y, vx, vy, calor]
        self._dirty_cache: QRect | None = None

    # --- Configuração ---

    @property
    def ramp(self) -> Ramp | None:
        return self._ramp

    def set_ramp(self, ramp: Ramp | None):
        if ramp is self._ramp:
            return
        self._ramp = ramp
        self._plain = self._full = self._dim_strip = None
        self._dim_built = False
        self._full_brush = None
        self._bg_stops = []
        self._card_stops = []
        self._bg_grad = self._card_grad = None
        self._brushes.clear()
        if ramp is None:
            self.active.clear()
            self._dirty_cache = None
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
        """Com ladrilho horizontal periódico (`TILE_W = 728 px`) e sobra (`overscan`):
        - Mudar a LARGURA nunca invalida `_full` nem `_plain` (0 ms de reconstrução até 4K+).
        - Mudar a ALTURA marca `_stale = True` mantendo `_full` pronto durante o arrasto; o rebuild nítido
          roda em background no fim do arrasto (`_settle_size`), sem travar a GUI thread."""
        if size == self._size:
            return
        self._size = QSize(size)
        ov = self._overscan
        gw, gh = self._grid_size.width(), self._grid_size.height()
        if ov and self._full is not None:
            # Ladrilho horizontal periódico: alargar/estreitar só atualiza `_cols`/`_grid_size` se saiu da sobra
            need_w = not (size.width() <= gw <= size.width() + 3 * ov)
            need_h = not (size.height() <= gh <= size.height() + 3 * ov)
            if need_w or need_h:
                new_gw = (size.width() + ov) if need_w else gw
                new_gh = (size.height() + ov) if need_h else gh
                self._grid_size = QSize(new_gw, new_gh)
                new_cols = int(math.ceil(new_gw / self.cell))
                new_rows = int(math.ceil(new_gh / self.cell))
                if new_cols != self._cols:
                    self._cols = new_cols
                    self._cells = []
                    self.active.clear()
                    self._dirty_cache = None
                if new_rows != self._rows:
                    self._rows = new_rows
                    self._cells = []
            if size.height() != self._built_h or size.height() > self._full_h:
                self._stale = True
            return
        if ov and size.width() <= gw <= size.width() + 3 * ov and size.height() <= gh <= size.height() + 3 * ov:
            if size.height() != self._built_h:
                self._stale = True
            return
        self._grid_size = QSize(size.width() + ov, size.height() + ov)
        self._cols = int(math.ceil(self._grid_size.width() / self.cell))
        self._rows = int(math.ceil(self._grid_size.height() / self.cell))
        self._built_h = size.height()
        self._stale = False
        self._plain = self._full = self._dim_strip = None
        self._dim_built = False
        self._full_brush = None
        self._bg_stops = []
        self._card_stops = []
        self._bg_grad = self._card_grad = None
        self._cells = []
        self.active.clear()   # o índice dos pontos muda com o número de colunas
        self._dirty_cache = None

    def is_stale(self) -> bool:
        return self._stale

    def refresh(self) -> bool:
        """Refaz os tons para a altura atual (depois do arrasto). True se algo mudou."""
        if not self._stale:
            return False
        self._stale = False
        self._built_h = self._size.height()
        ov = self._overscan
        if ov:
            gh = self._size.height() + ov
            if gh != self._grid_size.height():
                self._grid_size = QSize(self._grid_size.width(), gh)
                self._rows = int(math.ceil(gh / self.cell))
        self._plain = self._full = self._dim_strip = None
        self._dim_built = False
        self._full_brush = None
        self._bg_stops = []
        self._card_stops = []
        self._bg_grad = self._card_grad = None
        self._cells = []   # mesmas colunas: os pontos animados seguem válidos
        return True

    def set_dim(self, rect: QRectF):
        if rect != self._dim:
            self._dim = QRectF(rect)
            self._dim_strip = None
            self._dim_built = False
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
        cached = self._dirty_cache
        if cached is not None:
            return cached
        cols_n = self._cols
        min_c = max_c = min_r = max_r = None
        for i in self.active:
            col = i % cols_n
            row = i // cols_n
            if min_c is None:
                min_c = max_c = col
                min_r = max_r = row
            else:
                if col < min_c:
                    min_c = col
                elif col > max_c:
                    max_c = col
                if row < min_r:
                    min_r = row
                elif row > max_r:
                    max_r = row
        c = self.cell
        pad = self.reach * 0.22 + c
        res = QRectF(min_c * c - pad, min_r * c - pad, (max_c - min_c + 1) * c + 2 * pad,
                     (max_r - min_r + 1) * c + 2 * pad).toAlignedRect()
        self._dirty_cache = res
        return res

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
        r2 = r * r
        cols_n = self._cols
        active = self.active
        added = False
        for row in range(max(0, int((py - r) / c)), min(self._rows, int((py + r) / c) + 1)):
            dy = (row + 0.5) * c - py
            dy2 = dy * dy
            row_base = row * cols_n
            for col in range(max(0, int((px - r) / c)), min(cols_n, int((px + r) / c) + 1)):
                idx = row_base + col
                if idx not in active:
                    dx = (col + 0.5) * c - px
                    if dx * dx + dy2 < r2:
                        active[idx] = [0.0, 0.0, 0.0, 0.0, 0.0]
                        added = True
        if added:
            self._dirty_cache = None

    def step(self, dt: float) -> bool:
        """Um quadro. Devolve True enquanto algo ainda se move."""
        self.wake()
        if not self.active:
            self._dirty_cache = None
            return False
        moving = False
        xx, xv, vx, vv = spring_step(dt)
        rise, fall = 1.0 - math.exp(-dt / _RISE_S), 1.0 - math.exp(-dt / _FALL_S)
        gone = []
        cells = self.cells()
        ptr = self.pointer
        px = ptr[0] if ptr is not None else 0.0
        py = ptr[1] if ptr is not None else 0.0
        has_ptr = ptr is not None
        reach = self.reach
        reach_sq = reach * reach
        inv_reach = 1.0 / reach
        reach_k = reach * 0.217
        sqrt = math.sqrt
        for idx, s in self.active.items():
            x, y, _tone, dim = cells[idx]
            tx = ty = th = 0.0
            if has_ptr:
                dx = x - px
                dy = y - py
                d2 = dx * dx + dy * dy
                if d2 < reach_sq:
                    d = sqrt(d2)
                    q = 1.0 - d * inv_reach
                    u = q * q * (3.0 - 2.0 * q)
                    m = DIM if dim else 1.0
                    k = u * u * reach_k / (d + 1.0) * m
                    tx = dx * k
                    ty = dy * k
                    th = u * 0.45 * m
            ox, oy, sx, sy, heat = s
            ex = ox - tx
            ey = oy - ty
            nx = tx + xx * ex + xv * sx
            nsx = vx * ex + vv * sx
            ny = ty + xx * ey + xv * sy
            nsy = vx * ey + vv * sy
            nh = heat + (th - heat) * (rise if th > heat else fall)
            if (abs(nx - tx) < 0.05 and abs(ny - ty) < 0.05 and abs(nsx) < 1.0 and abs(nsy) < 1.0
                    and abs(nh - th) < 0.004):
                s[0], s[1], s[2], s[3], s[4] = tx, ty, 0.0, 0.0, th
                if tx == 0.0 and ty == 0.0 and th == 0.0:
                    gone.append(idx)
            else:
                s[0], s[1], s[2], s[3], s[4] = nx, ny, nsx, nsy, nh
                moving = True
        if gone:
            active = self.active
            for idx in gone:
                del active[idx]
            self._dirty_cache = None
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
        self._dirty_cache = None

    # --- Desenho ---

    def tile_width(self) -> int:
        return self._tile_w or (int(TILE_W) if self._overscan > 0 else max(1, self._grid_size.width()))

    def full_height(self) -> int:
        return self._full_h

    def build_spec(self, dpr: float, target_h: int | None = None) -> tuple | None:
        """Snapshot imutável para rasterizar `_plain`/`_full`/`_dim_strip` (seguro para worker thread)."""
        if self._ramp is None or self._size.isEmpty() or not self._bg:
            return None
        h = self._size.height() if target_h is None else int(target_h)
        gh = max(h + self._overscan, 1)
        tw = int(TILE_W) if self._overscan > 0 else max(1, self._grid_size.width())
        bg_rgbs = tuple((c.red(), c.green(), c.blue()) for c in self._bg)
        dot_rgbs = tuple((round(d[0]), round(d[1]), round(d[2])) for d in self._dots)
        radii = tuple(self._radii)
        dim_t = (
            (self._dim.x(), self._dim.y(), self._dim.width(), self._dim.height())
            if not self._dim.isEmpty()
            else None
        )
        return (h, tw, gh, float(dpr), float(self.cell), bool(self._nav_safe), bg_rgbs, dot_rgbs, radii, dim_t)

    def commit_images(
        self,
        built_h: int,
        tile_w: int,
        grid_h: int,
        dpr: float,
        plain_img: QImage,
        tile_img: QImage,
        dim_img: QImage | None,
        dim_clip: QRectF,
    ):
        """Aplica na GUI thread as imagens já rasterizadas (custa ~1,5 ms em vez de 56–99 ms!)."""
        self._dpr = dpr
        self._built_h = built_h
        self._tile_w = tile_w
        self._full_h = grid_h
        if self._grid_size.height() != grid_h:
            self._grid_size = QSize(self._grid_size.width(), grid_h)
            self._rows = int(math.ceil(grid_h / self.cell))
        self._plain = QPixmap.fromImage(plain_img)
        self._plain.setDevicePixelRatio(dpr)
        self._full = QPixmap.fromImage(tile_img)
        self._full.setDevicePixelRatio(dpr)
        if dim_img is not None:
            self._dim_strip = QPixmap.fromImage(dim_img)
            self._dim_strip.setDevicePixelRatio(dpr)
            self._dim_clip = dim_clip
        else:
            self._dim_strip = None
            self._dim_clip = QRectF()
        self._dim_built = True
        self._full_brush = None
        self._bg_stops = []
        self._card_stops = []
        self._bg_grad = self._card_grad = None
        self._cells = []
        self._stale = (self._size.height() != self._built_h)

    def _ensure(self, dpr: float):
        if self._ramp is None or self._size.isEmpty():
            return
        if dpr != self._dpr:
            self._dpr = dpr
            self._plain = self._full = self._dim_strip = None
            self._dim_built = False
            self._full_brush = None
        if self._plain is None or self._full is None:
            spec = self.build_spec(dpr, target_h=self._built_h or self._size.height())
            if spec is None:
                return
            plain_img, tile_img, dim_img, dim_clip = _render_grid_images(*spec)
            self.commit_images(spec[0], spec[1], spec[2], spec[3], plain_img, tile_img, dim_img, dim_clip)
        elif not self._dim_built:
            # Só o retângulo de dim mudou (ex.: _fit): reconstrói só a faixa pequena da barra lateral (~1,5 ms)
            if self._dim.isEmpty():
                self._dim_strip = None
                self._dim_clip = QRectF()
            else:
                spec = self.build_spec(dpr, target_h=self._built_h or self._size.height())
                if spec is not None:
                    _, _, dim_img, dim_clip = _render_grid_images(*spec)
                    if dim_img is not None:
                        self._dim_strip = QPixmap.fromImage(dim_img)
                        self._dim_strip.setDevicePixelRatio(dpr)
                        self._dim_clip = dim_clip
            self._dim_built = True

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
        if self._plain is None:
            return None
        w = max(1, self._grid_size.width())
        gh = max(1, self._full_h or self._grid_size.height())
        if self._plain.width() >= round(w * dpr):
            return self._plain
        pm = QPixmap(max(1, round(w * dpr)), max(1, round(gh * dpr)))
        pm.setDevicePixelRatio(dpr)
        p = QPainter(pm)
        p.drawPixmap(QRectF(0.0, 0.0, float(w), float(gh)), self._plain,
                     QRectF(0.0, 0.0, float(self._plain.width()), float(self._plain.height())))
        p.end()
        return pm

    def full_brush(self, dpr: float) -> QBrush | None:
        """QBrush cacheado da grade inteira pronta (evita recriar QBrush + QTransform em cada StageCard)."""
        self._ensure(dpr)
        if self._full is None:
            return None
        if self._full_brush is None:
            br = QBrush(self._full)
            if dpr != 1.0:
                br.setTransform(QTransform.fromScale(1.0 / dpr, 1.0 / dpr))
            self._full_brush = br
        return self._full_brush

    def card_gradient(self, origin_y: float) -> QLinearGradient | None:
        """Degradê vertical opaco com fundo + película do cartão pré-misturados: reaproveita o mesmo
        QLinearGradient (0 alocações e 0 cópia das 33 paradas por cartão/quadro)."""
        if self._ramp is None or self._built_h <= 0 or not self._card_bg:
            return None
        if self._card_grad is None:
            h = self._built_h
            self._card_stops = [
                (i / 32.0, self._card_bg[round(self.position(i / 32.0 * h) * (STEPS - 1))])
                for i in range(33)
            ]
            grad = QLinearGradient(0.0, 0.0, 0.0, float(h))
            grad.setStops(self._card_stops)
            self._card_grad = grad
        self._card_grad.setStart(0.0, -origin_y)
        self._card_grad.setFinalStop(0.0, self._built_h - origin_y)
        return self._card_grad

    def plain_gradient(self, origin_y: float) -> QLinearGradient | None:
        """Degradê vertical opaco do fundo sem pontos (rótulos diretos sobre o campo)."""
        if self._ramp is None or self._built_h <= 0 or not self._bg:
            return None
        if self._bg_grad is None:
            h = self._built_h
            self._bg_stops = [
                (i / 32.0, self._bg[round(self.position(i / 32.0 * h) * (STEPS - 1))])
                for i in range(33)
            ]
            grad = QLinearGradient(0.0, 0.0, 0.0, float(h))
            grad.setStops(self._bg_stops)
            self._bg_grad = grad
        self._bg_grad.setStart(0.0, -origin_y)
        self._bg_grad.setFinalStop(0.0, self._built_h - origin_y)
        return self._bg_grad

    def paint(self, p: QPainter, clip: QRectF, dpr: float, holes: list[QRectF] | None = None):
        """Degradê + pontos da área `clip` (coordenadas da grade). `holes`: o que está coberto (não vale desenhar)."""
        self._ensure(dpr)
        if self._full is None:
            return
        p.save()
        p.setClipRect(clip, Qt.ClipOperation.IntersectClip)
        tw = self.tile_width()
        fh = max(1, self._full_h)
        if self._size.height() > fh:
            # Arrasto vertical além da sobra: estica suavemente o ladrilho pronto (0,3 ms) até o worker terminar
            sy = self._size.height() / float(fh)
            p.save()
            p.scale(1.0, sy)
            scaled_clip = QRectF(clip.x(), clip.y() / sy, clip.width(), clip.height() / sy)
            p.drawTiledPixmap(scaled_clip, self._full, QPointF(scaled_clip.x() % tw, scaled_clip.y()))
            if self._dim_strip is not None and scaled_clip.intersects(self._dim_clip):
                p.drawPixmap(self._dim_clip.topLeft(), self._dim_strip)
            p.restore()
        else:
            p.drawTiledPixmap(clip, self._full, QPointF(clip.x() % tw, clip.y()))
            if self._dim_strip is not None and clip.intersects(self._dim_clip):
                p.drawPixmap(self._dim_clip.topLeft(), self._dim_strip)
        if self.active:
            self._paint_active(p, clip, dpr, holes or [])
        p.restore()

    def _paint_active(self, p: QPainter, clip: QRectF, dpr: float, holes: list[QRectF]):
        dirty = self.dirty_rect()
        if dirty.isEmpty() or not clip.intersects(QRectF(dirty)):
            return
        c = self.cell
        cells = self.cells()
        x0, y0, x1, y1 = clip.left() - 24, clip.top() - 24, clip.right() + 24, clip.bottom() + 24
        covered = [(h.left() + 18, h.top() + 18, h.right() - 18, h.bottom() - 18) for h in holes]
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
        # 1. Apaga os pontos parados dessas células usando a faixa vertical 1D `_plain` (1 px de largura)
        pw = float(self._plain.width())
        for x, y, n in _runs([i for i, _s in shown], self._cols):
            r = QRectF(x * c, y * c, n * c, c)
            p.drawPixmap(r, self._plain, QRectF(0.0, r.y() * dpr, pw, r.height() * dpr))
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


class DotField(QWidget):
    """Fundo do Hub no tema Outono. Nos outros temas fica oculto e não faz nada."""

    _tile_ready = Signal(int, object)

    def __init__(self, shell: QWidget, sidebar: QWidget, stack: QWidget):
        super().__init__(shell)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._sidebar = sidebar
        self._stack = stack
        self._theme: HubTheme | None = None
        self._line_pen = QPen(Qt.PenStyle.NoPen)
        self._grid = DotGrid(nav_safe=True, overscan=OVERSCAN_PX)
        self._settle = QTimer(self)           # fim do arrasto da borda: tons da altura final em background
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(self._settle_size)
        self._build_gen = 0
        # Em produção (`app.exec()`), o rebuild do settle roda fora da GUI thread; em `QTest.qWait()` do PySide6,
        # o qWait segura o GIL, então testes determinísticos rodam no mesmo ciclo (testes async podem ativar explicitamente).
        self._async_settle = os.environ.get("PYTEST_CURRENT_TEST") is None
        self._tile_ready.connect(self._on_tile_ready, Qt.ConnectionType.QueuedConnection)
        self._nav_buttons: list[QWidget] = []
        self._scrolling = False
        self._scrollers: set[int] = set()
        self._watched: dict[int, QWidget] = {}   # cartões, palcos e rótulos que o campo pinta
        self._watched_roles: dict[int, str | None] = {}   # papel cacheado (evita property('class') por Paint)
        self._card_widgets: dict[int, QWidget] = {}       # role == 'card' (O(1) em _invalidate e paintEvent)
        self._stage_widgets: dict[int, QWidget] = {}      # role == 'stage' (O(1) em _invalidate)
        self._text_rect_cache: dict[int, tuple[tuple, QRect]] = {}   # cache de _text_rect (evita TextWordWrap por quadro)
        self._window_handle: QObject | None = None
        self._last = 0.0
        self._timer = FrameTimer(self)
        self._timer.timeout.connect(self._tick)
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
        self._theme = theme
        self._line_pen = QPen(QColor(theme.line), 1.0)
        self._build_gen += 1
        self._settle.stop()
        ramp = ramp_for(theme.mode, theme.backdrop)
        self._grid.set_ramp(ramp)
        if ramp is None:
            self._timer.stop()
            self._grid.pointer = None
            self._scrolling = False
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
        if not self._nav_buttons:
            self._nav_buttons = [b for b in self._sidebar.findChildren(QWidget) if b.property("class") == "NavButton"]
        rect = QRect()
        alive: list[QWidget] = []
        for b in self._nav_buttons:
            try:
                rect = rect.united(QRect(b.mapTo(shell, QPoint(0, 0)), b.size()))
                alive.append(b)
            except RuntimeError:
                pass
        self._nav_buttons = alive
        self._grid.set_dim(QRectF(rect))

    def _settle_size(self):
        """Reconstrói o ladrilho da altura final em background (`QImage` thread-safe):
        ~0 ms de travamento na GUI thread (antes congelava 36–71 ms ao soltar o redimensionamento)."""
        if not self.is_active() or not self._grid.is_stale():
            return
        dpr = self.devicePixelRatioF() or 1.0
        spec = self._grid.build_spec(dpr)
        if spec is None:
            return
        self._build_gen += 1
        gen = self._build_gen

        if not self._async_settle:
            imgs = _render_grid_images(*spec)
            self._on_tile_ready(gen, (spec[0], spec[1], spec[2], spec[3], imgs))
            return

        def _worker():
            try:
                imgs = _render_grid_images(*spec)
            except Exception:
                return
            try:
                self._tile_ready.emit(gen, (spec[0], spec[1], spec[2], spec[3], imgs))
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name="Aimedget-DotTile", daemon=True).start()

    def _on_tile_ready(self, gen: int, payload: tuple):
        if gen != self._build_gen or not self.is_active():
            return
        built_h, tile_w, grid_h, dpr, (plain_img, tile_img, dim_img, dim_clip) = payload
        self._grid.commit_images(built_h, tile_w, grid_h, dpr, plain_img, tile_img, dim_img, dim_clip)
        self.update()
        for w in list(self._watched.values()):
            try:
                if w.isVisible():
                    w.update()
            except RuntimeError:
                pass

    def card_color(self, w: QWidget) -> QColor:
        """Cor do cartão na altura do centro de `w`."""
        ramp = self._grid.ramp
        y = w.mapTo(self.parentWidget(), w.rect().center()).y()
        base = sample_color(ramp.bg, self._grid.position(y))
        r, g, b, a = ramp.card
        return QColor(*(round(u + (v - u) * a) for u, v in zip(base, (r, g, b))))

    # --- Quem o campo pinta ---

    def rescan(self):
        """Passa a pintar os cartões da página atual (chamar ao trocar de página ou quando a página muda)."""
        page = self._stack.currentWidget()
        if not self.is_active() or page is None:
            return
        scroll = getattr(page, "scroll", None)
        smooth = getattr(scroll, "_smooth", None)
        if smooth is not None and id(smooth) not in self._scrollers:
            sid = id(smooth)
            self._scrollers.add(sid)
            smooth.scroll_started.connect(self._on_scroll_started)
            smooth.scroll_finished.connect(self._on_scroll_finished)
            smooth.destroyed.connect(lambda _=None, k=sid: self._scrollers.discard(k))
        content = getattr(page, "content_widget", page)
        targets: list[tuple[QWidget, str | None]] = [(content, None)]
        for w in content.findChildren(QWidget):
            role = _role(w, content)
            if role is not None:
                targets.append((w, role))
        for w, role in targets:
            wid = id(w)
            self._watched_roles[wid] = role
            if role == "card":
                self._card_widgets[wid] = w
            elif role == "stage":
                self._stage_widgets[wid] = w
            if wid not in self._watched:
                self._watched[wid] = w
                w.installEventFilter(self)
                w.destroyed.connect(
                    lambda _=None, k=wid: (
                        self._watched.pop(k, None),
                        self._watched_roles.pop(k, None),
                        self._card_widgets.pop(k, None),
                        self._stage_widgets.pop(k, None),
                        self._text_rect_cache.pop(k, None),
                    )
                )

    def _forget(self):
        for w in list(self._watched.values()):
            try:
                w.removeEventFilter(self)
            except RuntimeError:
                pass
        self._watched.clear()
        self._watched_roles.clear()
        self._card_widgets.clear()
        self._stage_widgets.clear()
        self._text_rect_cache.clear()

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self._window_handle:
            if kind == QEvent.Type.MouseMove:
                self._point(event.position())
            elif kind in (QEvent.Type.Leave, QEvent.Type.Hide):
                self._point(None)
            return False
        if not self.is_active():
            return False
        if obj is self.parentWidget():
            if kind == QEvent.Type.Resize:
                self._fit()
                if self._grid.is_stale():
                    self._settle.start()
            return False
        if id(obj) in self._watched:
            if kind == QEvent.Type.Paint:
                return self._paint_target(obj, event.region())
            elif kind == QEvent.Type.LayoutRequest:   # só o conteúdo da página avisa: cartões novos
                self.rescan()
        return False

    def _paint_target(self, w: QWidget, region: QRegion) -> bool:
        role = self._watched_roles.get(id(w))
        ramp = self._grid.ramp
        if role is None or ramp is None:
            return False
        origin = w.mapTo(self.parentWidget(), QPoint(0, 0))
        dpr = self.devicePixelRatioF() or 1.0
        # Para QFrame/WidgetCard sem paintEvent customizado, desenha fundo + borda 1 px em 1 passada só
        # e consome o evento Paint — elimina a 2ª passada de QStyleSheetStyle em cada card/frame de rolagem.
        consume = role in ("card", "stage") and (type(w).paintEvent is QFrame.paintEvent)
        p = QPainter(w)
        p.setClipRegion(region)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if role == "stage":
            r = QRectF(w.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            stage_shell = QRect(origin, w.size())
            dirty = self._grid.dirty_rect() if self._grid.active else QRect()
            has_active = not dirty.isEmpty() and dirty.intersects(stage_shell)
            br = self._grid.full_brush(dpr)
            full_pm = self._grid._full
            fh = self._grid.full_height()
            tw = self._grid.tile_width()
            can_fast_stage = (
                br is not None
                and full_pm is not None
                and self._grid._size.height() <= fh
                and origin.y() >= 0
                and origin.y() + w.height() <= fh
            )
            if can_fast_stage:
                ww, wh = float(w.width()), float(w.height())
                if wh > 18.0 and ww > 2.0:
                    # Miolo retangular em drawTiledPixmap 1:1 sem transformação/AA (5x mais rápido que QBrush+RR)
                    # e só as duas faixas de 8,5 px dos cantos arredondados com Antialiasing.
                    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                    mid_h = wh - 16.0
                    dst_mid = QRectF(0.5, 8.0, ww - 1.0, mid_h)
                    p.drawTiledPixmap(dst_mid, full_pm, QPointF((origin.x() + 0.5) % tw, origin.y() + 8.0))
                    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(br)
                    p.setBrushOrigin(-origin)
                    p.save()
                    p.setClipRect(QRectF(0.0, 0.0, ww, 8.5), Qt.ClipOperation.IntersectClip)
                    p.drawRoundedRect(r, 8.0, 8.0)
                    p.restore()
                    p.save()
                    p.setClipRect(QRectF(0.0, wh - 8.5, ww, 8.5), Qt.ClipOperation.IntersectClip)
                    p.drawRoundedRect(r, 8.0, 8.0)
                    p.restore()
                else:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(br)
                    p.setBrushOrigin(-origin)
                    p.drawRoundedRect(r, 8.0, 8.0)
                if has_active:
                    active_clip = QRectF(stage_shell.intersected(dirty))
                    p.save()
                    path = QPainterPath()
                    path.addRoundedRect(r, 8.0, 8.0)
                    p.setClipPath(path, Qt.ClipOperation.IntersectClip)
                    p.translate(-origin)
                    self._grid._paint_active(p, active_clip, dpr, [])
                    p.restore()
                if consume:
                    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    p.setPen(self._line_pen)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRoundedRect(r, 8.0, 8.0)
                p.end()
                return consume
            p.save()
            path = QPainterPath()
            path.addRoundedRect(r, 8, 8)
            p.setClipPath(path, Qt.ClipOperation.IntersectClip)
            p.translate(-origin)
            self._grid.paint(p, QRectF(region.boundingRect().translated(origin)), dpr)
            p.restore()
            if consume:
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p.setPen(self._line_pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(r, 8.0, 8.0)
        elif role == "card":
            grad = self._grid.card_gradient(float(origin.y()))
            if grad is None:
                p.end()
                return False
            p.setPen(self._line_pen if consume else Qt.PenStyle.NoPen)
            p.setBrush(grad)
            rect = QRectF(w.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            p.drawRoundedRect(rect, CARD_RADIUS, CARD_RADIUS)
        else:   # rótulo direto no fundo: o degradê sem pontos, em células inteiras para não cortar losangos
            grad = self._grid.plain_gradient(float(origin.y()))
            if grad is None:
                p.end()
                return False
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            c = self._grid.cell
            wid = id(w)
            if isinstance(w, QLabel):
                tkey = (w.width(), w.height(), w.text())
                cached = self._text_rect_cache.get(wid)
                if cached is not None and cached[0] == tkey:
                    tr = cached[1]
                else:
                    tr = _text_rect(w)
                    self._text_rect_cache[wid] = (tkey, tr)
            else:
                tr = w.rect()
            text = tr.translated(origin)
            x0, y0 = math.floor(text.left() / c) * c, math.floor(text.top() / c) * c
            x1, y1 = math.ceil((text.right() + 1) / c) * c, math.ceil((text.bottom() + 1) / c) * c
            p.drawRect(QRectF(x0 - origin.x(), y0 - origin.y(), x1 - x0, y1 - y0))
        p.end()
        return consume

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

    def _on_scroll_started(self):
        """Prioriza o frame pacing da rolagem suave (~300 ms): pausa ticks dos losangos durante o deslize."""
        self._scrolling = True
        if self._timer.isActive():
            self._timer.stop()

    def _on_scroll_finished(self):
        self._scrolling = False
        if not self.is_active() or not self.isVisible():
            return
        if (self._grid.pointer is not None or self._grid.active) and animations_enabled():
            if not self._timer.isActive():
                self._last = time.perf_counter()
                self._timer.start(refresh_interval_ms(self))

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
        if self._scrolling:
            return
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
        if css == "HubCard":
            return list(self._card_widgets.values())
        if css == "StageCard":
            return list(self._stage_widgets.values())
        return [w for w in self._watched.values() if w.property("class") == css]

    def _invalidate(self, rect: QRect):
        """Repinta só onde os pontos aparecem: fora dos cartões, mais os palcos."""
        if rect.isEmpty():
            return
        shell = self.parentWidget()
        origin_pt = QPoint(0, 0)
        region, stages = QRegion(rect), QRegion()
        for w in self._card_widgets.values():
            if w.isVisible():
                r = QRect(w.mapTo(shell, origin_pt), w.size())
                if r.intersects(rect):
                    region = region.subtracted(QRegion(r.adjusted(1, 1, -1, -1)))
        for w in self._stage_widgets.values():
            if w.isVisible():
                r = QRect(w.mapTo(shell, origin_pt), w.size())
                if r.intersects(rect):
                    stages = stages.united(QRegion(r.intersected(rect)))
        out = region.united(stages)
        if not out.isEmpty():
            self.update(out)

    def paintEvent(self, event):
        shell = self.parentWidget()
        ev_region = event.region()
        bounds = ev_region.boundingRect()
        origin_pt = QPoint(0, 0)
        rad = int(math.ceil(CARD_RADIUS))
        cards: list[QRectF] = []
        paint_region = QRegion(ev_region)
        for w in self._card_widgets.values():
            if not w.isVisible():
                continue
            r = QRect(w.mapTo(shell, origin_pt), w.size())
            if not r.intersects(bounds):
                continue
            cards.append(QRectF(r))
            # Subtrai o interior opaco do cartão (preservando os 4 cantos arredondados de raio CARD_RADIUS):
            # evita pintar _full por baixo de cartões que serão 100% cobertos logo em seguida (0% perda visual).
            if w.graphicsEffect() is None and r.width() > 2 * rad + 2 and r.height() > 2 * rad + 2:
                paint_region = paint_region.subtracted(QRegion(r.adjusted(1, rad, -1, -rad)))
                paint_region = paint_region.subtracted(QRegion(r.adjusted(rad, 1, -rad, -1)))
        if paint_region.isEmpty():
            return
        p = QPainter(self)
        p.setClipRegion(paint_region)
        self._grid.paint(p, QRectF(paint_region.boundingRect()), self.devicePixelRatioF(), cards)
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
